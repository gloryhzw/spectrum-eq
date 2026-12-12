// foo_spectrum_eq - Spectrum EQ inside foobar2000, for outputs that bypass Windows' audio effects.
//
// WASAPI exclusive mode and ASIO send foobar's audio straight to the DAC, so the system-wide
// AudioFilter EQ (afx_apo.dll in audiodg) never sees it. This DSP runs the SAME engine (afx_apo.cpp is
// included with its APO / COM part switched off) on the SAME config file the Spectrum app writes:
//
//   C:\ProgramData\AudioFilterEQ\eq.txt    (preset, biquads, preamp, 'fir L|R <path with {fs}>')
//
// so a preset picked in Spectrum applies here too (a change-notification thread picks up every save at once), at the track's own sample rate (FIR files must exist
// for that rate; without one the FIR part is skipped and logged, the biquads still run).
//
// Auto mode: the DSP only processes while foobar's output device bypasses Windows (its name contains
// "exclusive", or the output is ASIO / kernel streaming). On a shared-mode device it passes audio
// through untouched - the system EQ already does the job there, and doing it twice would double it.
//
// Log: C:\ProgramData\AudioFilterEQ\foobar.log  (+ one line in foobar's console per state change).

#include <foobar2000/SDK/foobar2000.h>

#define AFX_ENGINE_ONLY
#define AFX_LOG_LEVEL 1
#define AFX_FIR_MAXTAPS 131072   // 192 kHz filter copies (4x the 48 kHz length) fit whole
#include "../apo/afx_apo.cpp"

#include <vector>

#define FOO_SEQ_VERSION "1.1"   // 1.0 first, 1.1 config file watch. spectrum.py reads "FOO_SEQ_VERSION=x.y;" from the DLL
DECLARE_COMPONENT_VERSION("Spectrum EQ (room correction for exclusive / ASIO)", FOO_SEQ_VERSION,
    "FOO_SEQ_VERSION=" FOO_SEQ_VERSION "; engine AFX_VERSION=" AFX_VERSION ";\n"
    "Runs the Spectrum EQ / AudioFilter engine inside foobar2000 when the output bypasses Windows "
    "(WASAPI exclusive, ASIO), reading C:\\ProgramData\\AudioFilterEQ\\eq.txt. Shared-mode outputs "
    "pass through untouched (the system-wide EQ already applies there).\n\n"
    "FFT: PFFFT (BSD-like licence). foobar2000 SDK (c) Peter Pawlowski.");
VALIDATE_COMPONENT_FILENAME("foo_spectrum_eq.dll");

namespace {

// {6B0C5E7A-3D2F-4C1B-9E8A-5F4D2C1B0A97}
const GUID guid_dsp = {0x6b0c5e7a, 0x3d2f, 0x4c1b, {0x9e, 0x8a, 0x5f, 0x4d, 0x2c, 0x1b, 0x0a, 0x97}};

struct OutputInfo { bool bypasses = false; pfc::string8 name; };

// Which output foobar plays to, and whether it skips Windows' effects (exclusive / ASIO / KS).
OutputInfo queryOutput() {
    OutputInfo r;
    try {
        outputCoreConfig_t cfg = output_manager::get()->getCoreConfig();
        output_entry::ptr e;
        if (!output_entry::g_find(cfg.m_output, e)) { r.name = "unknown output"; return r; }
        r.name = e->get_name();
        r.name << " : " << e->get_device_name(cfg.m_device);
        pfc::string8 low = r.name;
        for (t_size i = 0; i < low.length(); i++) {
            char c = low[i];
            if (c >= 'A' && c <= 'Z') low.set_char(i, c + 32);
        }
        r.bypasses = strstr(low, "exclusive") || strstr(low, "asio") || strstr(low, "kernel streaming");
    } catch (std::exception const &ex) {
        r.name = pfc::string8("can't read the output setting: ") + ex.what();
    }
    return r;
}

void firReset(Fir *f) {                  // back to silence (after a seek): same filters, no history
    f->pos = 0; f->cnt = 0;
    for (int j = 0; j < MAXCH; j++) {
        FirCh &c = f->ch[j];
        ZeroMemory(c.in, sizeof c.in);
        ZeroMemory(c.out, sizeof c.out);
        if (c.fdl) ZeroMemory(c.fdl, (SIZE_T)FIR_HIST * FIR_SPEC * sizeof(float));
    }
}

void chainReset(Chain *c) {
    ZeroMemory(c->z, sizeof c->z);
    if (c->fir) firReset(c->fir);
}

// A new chain from the watcher thread, tagged with the rate it was built for.
struct Pending { Chain *c; unsigned rate; int bypass; };

class dsp_spectrum_eq : public dsp_impl_base {
public:
    dsp_spectrum_eq() {
        wcscpy_s(g_logPath, L"C:\\ProgramData\\AudioFilterEQ\\foobar.log");
        static volatile LONG once = 0;               // version line once per foobar session (Spectrum's menu reads it)
        if (!InterlockedExchange(&once, 1)) LOG_INFO("foo_spectrum_eq FOO_SEQ_VERSION=" FOO_SEQ_VERSION "; engine AFX_VERSION=" AFX_VERSION "; loaded");
        m_stop = CreateEventW(NULL, TRUE, FALSE, NULL);
        if (m_stop) m_thread = CreateThread(NULL, 0, watcherMain, this, 0, NULL);
    }
    ~dsp_spectrum_eq() {
        if (m_thread) { SetEvent(m_stop); WaitForSingleObject(m_thread, 5000); CloseHandle(m_thread); }
        if (m_stop) CloseHandle(m_stop);
        if (Pending *p = (Pending *)InterlockedExchangePointer((PVOID volatile *)&m_pending, NULL)) { freeChain(p->c); delete p; }
        if (m_chain) freeChain(m_chain);
    }

    static GUID g_get_guid() { return guid_dsp; }
    static void g_get_name(pfc::string_base &out) { out = "Spectrum EQ (exclusive / ASIO)"; }

    bool on_chunk(audio_chunk *chunk, abort_callback &) override {
        const unsigned rate = chunk->get_srate(), nch = chunk->get_channels();
        const t_size frames = chunk->get_sample_count();
        if (!frames || !nch) return true;
        m_lastRate = rate; m_lastNch = nch; m_lastCfg = chunk->get_channel_config();

        const DWORD now = GetTickCount();
        if (m_checked == 0 || now - m_checked > 2000) {     // output device, every 2 s (needs a restart to change anyway)
            m_checked = now ? now : 1;
            pollOutput();
        }
        if (!m_active) return true;
        if (rate != m_rate) loadNow(rate);                   // first chunk / new sample rate: build it right here
        if (Pending *p = (Pending *)InterlockedExchangePointer((PVOID volatile *)&m_pending, NULL)) {
            if (p->rate != m_rate) freeChain(p->c);          // built for a rate we no longer play
            else if (m_chain) takeOver(p->c);                // from the watcher: crossfade into it below
            else m_chain = p->c;                             // there was no config before: start with it
            delete p;
        }
        if (!m_chain) return true;

        // engine works in float, interleaved; foobar x64 hands doubles
        audio_sample *d = chunk->get_data();
        const t_size n = frames * nch;
        if (m_buf.size() < n) m_buf.resize(n);
        for (t_size i = 0; i < n; i++) m_buf[i] = (float)d[i];

        unsigned csr = _mm_getcsr();
        _mm_setcsr(csr | 0x8040);                            // flush denormals to zero
        if (m_old) {                                         // config changed: crossfade old -> new over this chunk
            if (m_tmp.size() < n) m_tmp.resize(n);
            memcpy(m_tmp.data(), m_buf.data(), n * sizeof(float));
            runChain(m_old, m_buf.data(), (UINT32)frames, (int)nch);
            runChain(m_chain, m_tmp.data(), (UINT32)frames, (int)nch);
            const float inv = frames > 1 ? 1.0f / (float)(frames - 1) : 1.0f;
            for (t_size i = 0; i < frames; i++) {
                const float t = i * inv;
                float *a = &m_buf[i * nch], *b = &m_tmp[i * nch];
                for (unsigned j = 0; j < nch; j++) a[j] += (b[j] - a[j]) * t;
            }
            freeChain(m_old);
            m_old = NULL;
        } else {
            runChain(m_chain, m_buf.data(), (UINT32)frames, (int)nch);
        }
        _mm_setcsr(csr);
        for (t_size i = 0; i < n; i++) d[i] = (audio_sample)m_buf[i];
        return true;
    }

    // End of the stream: let the FIR give back the block it holds plus most of its tail.
    void on_endofplayback(abort_callback &) override {
        if (!m_active || !m_chain || !m_chain->fir || !m_lastRate || !m_lastNch) return;
        const t_size frames = FIR_B + 4096;
        std::vector<float> z(frames * m_lastNch, 0.0f);
        runChain(m_chain, z.data(), (UINT32)frames, (int)m_lastNch);
        std::vector<audio_sample> out(z.size());
        for (t_size i = 0; i < z.size(); i++) out[i] = z[i];
        insert_chunk(out.size())->set_data(out.data(), frames, m_lastNch, m_lastRate, m_lastCfg);
        chainReset(m_chain);
    }
    void on_endoftrack(abort_callback &) override {}
    void flush() override {                                  // seek / stop: drop what the filters hold
        if (m_old) { freeChain(m_old); m_old = NULL; }
        if (m_chain) chainReset(m_chain);
    }
    double get_latency() override {
        return (m_active && m_chain && m_rate) ? (double)chainLatency(m_chain) / m_rate : 0.0;
    }
    bool need_track_change_mark() override { return false; }

private:
    void pollOutput() {
        OutputInfo o = queryOutput();
        if (o.bypasses == m_active && o.name == m_outName) return;
        m_active = o.bypasses;
        m_outName = o.name;
        FB2K_console_formatter() << "Spectrum EQ: " << (m_active ? "ON - output bypasses Windows (" : "pass-through - shared output, the system EQ applies (")
                                 << o.name << ")";
        LOG_INFO("output %s: %s", o.name.c_str(), m_active ? "active" : "pass-through");
        if (!m_active && m_chain) {                          // free it; rebuilt when needed again
            freeChain(m_chain); m_chain = NULL;
            if (m_old) { freeChain(m_old); m_old = NULL; }
            m_rate = 0;
        }
        m_wantRate = m_active ? m_rate : 0;
    }

    static void report(const Chain *c, unsigned rate, int bypass, const char *how) {
        LOG_INFO("config loaded at %u Hz (%s): %d biquads, gain %.2f dB%s%s", rate, how, c->n, 20 * log10(c->gain),
                 bypass ? ", BYPASS" : "", FirS(c).b);
        FB2K_console_formatter() << "Spectrum EQ: config loaded at " << rate << " Hz (" << how << "): " << c->n
                                 << " biquads" << (bypass ? ", BYPASS" : "") << FirS(c).b;
    }

    // Audio thread, first chunk or a new rate: read the file now (the watcher keeps its own change tracking).
    void loadNow(unsigned rate) {
        FILETIME t = {0, 0}; DWORD sz = 0xFFFFFFFF; int bypass = 0, status = 0;
        Chain *c = readConfig((double)rate, &t, &sz, &bypass, &status);
        if (m_old) { freeChain(m_old); m_old = NULL; }
        if (m_chain) freeChain(m_chain);
        m_chain = c;
        m_rate = rate;
        m_loadedTime = t; m_loadedSize = sz;                 // the version loaded: the watcher continues from it
        m_wantRate = rate;                                   // (volatile = release: written after the two above)
        if (c) report(c, rate, bypass, "start");
        else LOG_ERR("can't read the config (%s) - pass-through", status == -1 ? "file missing" : "unreadable");
    }

    // Audio thread: switch to a chain from the watcher, carrying filter state over (crossfaded in on_chunk).
    void takeOver(Chain *c) {
        int k = m_chain->n < c->n ? m_chain->n : c->n;
        for (int i = 0; i < k; i++) CopyMemory(c->z[i], m_chain->z[i], sizeof c->z[i]);
        if (m_chain->fir && c->fir) firTakeOver(c->fir, m_chain->fir);
        if (m_old) freeChain(m_old);
        m_old = m_chain;
        m_chain = c;
    }

    // Watcher thread: sleeps on a change notification for the config folder (Spectrum writes eq.txt there);
    // a 1 s timeout re-checks anyway in case a notification is missed. Builds the new chain here, so loading
    // FIR files never holds up the audio, and hands it over through m_pending.
    static DWORD WINAPI watcherMain(LPVOID arg) {
        dsp_spectrum_eq *self = (dsp_spectrum_eq *)arg;
        WCHAR dir[MAX_PATH];
        wcscpy_s(dir, g_cfgPath);
        if (WCHAR *slash = wcsrchr(dir, L'\\')) *slash = 0;
        HANDLE ch = FindFirstChangeNotificationW(dir, FALSE, FILE_NOTIFY_CHANGE_LAST_WRITE | FILE_NOTIFY_CHANGE_FILE_NAME | FILE_NOTIFY_CHANGE_SIZE);
        if (ch == INVALID_HANDLE_VALUE) { ch = NULL; LOG_ERR("no change notification for the config folder - checking every second"); }
        FILETIME t = {0, 0}; DWORD sz = 0xFFFFFFFF; unsigned builtFor = 0;
        for (;;) {
            HANDLE hs[2] = {self->m_stop, ch};
            DWORD w = WaitForMultipleObjects(ch ? 2 : 1, hs, FALSE, 1000);
            if (w == WAIT_OBJECT_0) break;
            if (ch && w == WAIT_OBJECT_0 + 1) {
                FindNextChangeNotification(ch);
                Sleep(15);                                   // let the writer finish (Spectrum writes it in one go)
            }
            const unsigned rate = self->m_wantRate;
            if (!rate) continue;                             // not active / nothing playing yet
            if (rate != builtFor) {                          // the audio thread loaded this rate itself:
                builtFor = rate;                             // continue from the version it loaded, so a save
                t = self->m_loadedTime; sz = self->m_loadedSize;   // made since then is still picked up below
            }
            int bypass = 0, status = 0;
            Chain *c = readConfig((double)rate, &t, &sz, &bypass, &status);
            if (!c) continue;
            report(c, rate, bypass, "changed");
            Pending *p = new Pending{c, rate, bypass};
            if (Pending *old = (Pending *)InterlockedExchangePointer((PVOID volatile *)&self->m_pending, p)) {
                freeChain(old->c); delete old;               // not picked up yet: replaced by the newer one
            }
        }
        if (ch) FindCloseChangeNotification(ch);
        return 0;
    }

    Chain *m_chain = NULL, *m_old = NULL;                    // audio thread only
    Pending *volatile m_pending = NULL;                      // watcher -> audio thread
    volatile unsigned m_wantRate = 0;                        // audio thread -> watcher: rate to build for (0 = idle)
    FILETIME m_loadedTime = {0, 0};                          // config version the audio thread loaded (set before m_wantRate)
    DWORD m_loadedSize = 0xFFFFFFFF;
    HANDLE m_thread = NULL, m_stop = NULL;
    unsigned m_rate = 0, m_lastRate = 0, m_lastNch = 0, m_lastCfg = 0;
    DWORD m_checked = 0;
    bool m_active = false;
    pfc::string8 m_outName;
    std::vector<float> m_buf, m_tmp;
};

static dsp_factory_nopreset_t<dsp_spectrum_eq> g_factory;

}  // namespace
