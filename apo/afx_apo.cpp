// AudioFilter EQ - a minimal system-wide audio effect (APO) for Windows.
//
// Windows loads this DLL into audiodg.exe and calls APOProcess() every ~10 ms with the mixed
// float audio of the endpoint. We run a chain of biquad filters (high-pass, low-pass, peak,
// shelves) plus a gain, read from a text file that the control app writes:
//
//   C:\ProgramData\AudioFilterEQ\eq.txt
//     bypass 0
//     preamp -3.0                 dB
//     hp 45 24                    Hz, slope dB/oct (12/24/36/48, 0 = off)
//     lp 18000 12
//     peak 1000 -3 1.41           Hz, dB, Q
//     lowshelf 100 4 0.707
//     highshelf 10000 2 0.707
//
// Real-time rules: APOProcess never allocates, locks or does I/O. A background thread watches
// the file, builds a new filter chain and hands it over with an atomic pointer swap; the audio
// thread crossfades old -> new over one buffer so changes are click-free.

#include "apo_defs.h"
#include <math.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <xmmintrin.h>
#include <new>

static const CLSID CLSID_AfxApo =
    {0xCCA7328E, 0x7061, 0x402F, {0x86, 0x38, 0xED, 0x43, 0xD9, 0x0C, 0xA1, 0x55}};

static HMODULE g_module;
static volatile LONG g_objects, g_locks;
static WCHAR g_cfgPath[MAX_PATH] = L"C:\\ProgramData\\AudioFilterEQ\\eq.txt";
static WCHAR g_logPath[MAX_PATH] = L"C:\\ProgramData\\AudioFilterEQ\\apo.log";
// Clip statistics for spectrum.py (samples over 0 dBFS after the EQ), next to the config file.
static WCHAR g_statsPath[MAX_PATH] = L"C:\\ProgramData\\AudioFilterEQ\\stats.txt";

enum { MAXST = 64, MAXCH = 8 };

struct Stage { double b0, b1, b2, a1, a2; };

struct Chain {
    int n;                       // number of biquads (0 = bypass)
    double gain;                 // linear output gain
    Stage s[MAXST];
    double z[MAXST][MAXCH][2];   // per stage, per channel state
};

// ---------------------------------------------------------------- logging (non-RT only)
static void logf(const char *fmt, ...) {
    HANDLE h = CreateFileW(g_logPath, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL,
                           OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (h == INVALID_HANDLE_VALUE) return;
    LARGE_INTEGER sz;
    if (GetFileSizeEx(h, &sz) && sz.QuadPart > 512 * 1024) {   // keep it small
        CloseHandle(h);
        h = CreateFileW(g_logPath, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL,
                        CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
        if (h == INVALID_HANDLE_VALUE) return;
    }
    char buf[600];
    SYSTEMTIME t; GetLocalTime(&t);
    int n = _snprintf(buf, sizeof buf, "%04d-%02d-%02d %02d:%02d:%02d.%03d [%lu] ", t.wYear, t.wMonth,
                      t.wDay, t.wHour, t.wMinute, t.wSecond, t.wMilliseconds, GetCurrentProcessId());
    va_list ap; va_start(ap, fmt);
    int m = _vsnprintf(buf + n, sizeof buf - n - 3, fmt, ap);
    va_end(ap);
    if (m < 0) m = (int)(sizeof buf - n - 3);
    n += m; buf[n++] = '\r'; buf[n++] = '\n';
    DWORD w; WriteFile(h, buf, n, &w, NULL);
    CloseHandle(h);
}

// Compile-time log level (build.cmd sets it):  0 = errors only,  1 = + lifecycle & config loads
// (default; spectrum.py's "live" tick reads the config-loaded line),  2 = + every COM call (debug).
// Calls above the level are removed by the preprocessor: no code, no strings, no cost.
#ifndef AFX_LOG_LEVEL
#define AFX_LOG_LEVEL 1
#endif
#define LOG_ERR(...) logf(__VA_ARGS__)
#if AFX_LOG_LEVEL >= 1
#define LOG_INFO(...) logf(__VA_ARGS__)
#else
#define LOG_INFO(...) ((void)0)
#endif
#if AFX_LOG_LEVEL >= 2
#define LOG_DBG(...) logf(__VA_ARGS__)
#else
#define LOG_DBG(...) ((void)0)
#endif

static const char *guidStr(REFGUID g, char *buf) {
    _snprintf(buf, 40, "%08lX-%04X-%04X-%02X%02X-%02X%02X%02X%02X%02X%02X", g.Data1, g.Data2, g.Data3,
              g.Data4[0], g.Data4[1], g.Data4[2], g.Data4[3], g.Data4[4], g.Data4[5], g.Data4[6], g.Data4[7]);
    return buf;
}

struct GuidS { char b[40]; explicit GuidS(REFGUID g) { guidStr(g, b); } };   // GuidS(x).b inside a LOG_*

// ---------------------------------------------------------------- filter design (RBJ cookbook)
static const double PI = 3.14159265358979323846;

static bool design(Stage &st, const char *type, double f, double g, double q, double fs) {
    if (!(f > 1.0) || f >= fs * 0.499 || !(q > 0.01)) return false;
    double w0 = 2 * PI * f / fs, cw = cos(w0), sw = sin(w0), al = sw / (2 * q);
    double A = pow(10.0, g / 40.0), sA = sqrt(A);
    double b0, b1, b2, a0, a1, a2;
    if (!strcmp(type, "hp")) {
        b0 = (1 + cw) / 2; b1 = -(1 + cw); b2 = b0; a0 = 1 + al; a1 = -2 * cw; a2 = 1 - al;
    } else if (!strcmp(type, "lp")) {
        b0 = (1 - cw) / 2; b1 = 1 - cw; b2 = b0; a0 = 1 + al; a1 = -2 * cw; a2 = 1 - al;
    } else if (!strcmp(type, "peak")) {
        b0 = 1 + al * A; b1 = -2 * cw; b2 = 1 - al * A; a0 = 1 + al / A; a1 = -2 * cw; a2 = 1 - al / A;
    } else if (!strcmp(type, "lowshelf")) {
        b0 = A * ((A + 1) - (A - 1) * cw + 2 * sA * al);
        b1 = 2 * A * ((A - 1) - (A + 1) * cw);
        b2 = A * ((A + 1) - (A - 1) * cw - 2 * sA * al);
        a0 = (A + 1) + (A - 1) * cw + 2 * sA * al;
        a1 = -2 * ((A - 1) + (A + 1) * cw);
        a2 = (A + 1) + (A - 1) * cw - 2 * sA * al;
    } else if (!strcmp(type, "highshelf")) {
        b0 = A * ((A + 1) + (A - 1) * cw + 2 * sA * al);
        b1 = -2 * A * ((A - 1) + (A + 1) * cw);
        b2 = A * ((A + 1) + (A - 1) * cw - 2 * sA * al);
        a0 = (A + 1) - (A - 1) * cw + 2 * sA * al;
        a1 = 2 * ((A - 1) - (A + 1) * cw);
        a2 = (A + 1) - (A - 1) * cw - 2 * sA * al;
    } else return false;
    st.b0 = b0 / a0; st.b1 = b1 / a0; st.b2 = b2 / a0; st.a1 = a1 / a0; st.a2 = a2 / a0;
    return true;
}

// Butterworth of order slope/6 as cascaded 2nd-order sections (even orders only).
static void addButter(Chain *c, const char *type, double f, int slope, double fs) {
    int order = slope / 6;
    if (order < 2) return;
    order &= ~1;
    for (int k = 0; k < order / 2 && c->n < MAXST; k++) {
        double q = 1.0 / (2.0 * sin((2 * k + 1) * PI / (2.0 * order)));
        if (design(c->s[c->n], type, f, 0, q, fs)) c->n++;
    }
}

// Parse the config text into a fresh chain. Returns NULL on allocation failure.
static Chain *buildChain(const char *text, double fs, int *bypassOut) {
    Chain *c = (Chain *)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, sizeof(Chain));
    if (!c) return NULL;
    c->gain = 1.0;
    int bypass = 0;
    double preamp = 0;
    const char *p = text;
    while (*p) {
        char line[256]; int i = 0;
        while (*p && *p != '\n' && i < 255) line[i++] = *p++;
        while (*p && *p != '\n') p++;
        if (*p) p++;
        line[i] = 0;
        char *hash = strchr(line, '#'); if (hash) *hash = 0;
        char type[32] = {0}; double a = 0, b = 0, q = 0;
        int got = sscanf(line, "%31s %lf %lf %lf", type, &a, &b, &q);
        if (got < 2) continue;
        if (!strcmp(type, "bypass")) bypass = a != 0;
        else if (!strcmp(type, "preamp")) preamp = a;
        else if ((!strcmp(type, "hp") || !strcmp(type, "lp")) && got >= 3) addButter(c, type, a, (int)b, fs);
        else if (got >= 4 && fabs(b) < 0.005) continue;   // 0 dB peak/shelf = no-op: skip, costs nothing
        else if (got >= 4 && c->n < MAXST && fabs(b) <= 30 && design(c->s[c->n], type, a, b, q, fs)) c->n++;
    }
    if (preamp < -60) preamp = -60;
    if (preamp > 12) preamp = 12;
    c->gain = pow(10.0, preamp / 20.0);
    if (bypass) { c->n = 0; c->gain = 1.0; }
    *bypassOut = bypass;
    return c;
}

// Read the config file into a fresh chain if it changed since (*lastWrite, *lastSize), which are then
// updated. Returns the chain, or NULL: *status 0 = unchanged, -1 = file missing, -2 = can't read / no memory.
// Not real-time: called by LockForProcess (so the first buffer is already filtered) and the watcher thread.
static Chain *readConfig(double fs, FILETIME *lastWrite, DWORD *lastSize, int *bypass, int *status) {
    WIN32_FILE_ATTRIBUTE_DATA fa;
    if (!GetFileAttributesExW(g_cfgPath, GetFileExInfoStandard, &fa)) { *status = -1; return NULL; }
    if (CompareFileTime(&fa.ftLastWriteTime, lastWrite) == 0 && fa.nFileSizeLow == *lastSize) { *status = 0; return NULL; }
    char text[16384];                            // on the stack: several engine instances may read at once
    HANDLE h = CreateFileW(g_cfgPath, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                           NULL, OPEN_EXISTING, 0, NULL);
    if (h == INVALID_HANDLE_VALUE) { *status = -2; return NULL; }   // being replaced, try again later
    DWORD got = 0;
    BOOL ok = ReadFile(h, text, sizeof text - 1, &got, NULL);
    CloseHandle(h);
    if (!ok) { *status = -2; return NULL; }
    text[got] = 0;
    Chain *c = buildChain(text, fs, bypass);
    if (!c) { *status = -2; return NULL; }
    *lastWrite = fa.ftLastWriteTime; *lastSize = fa.nFileSizeLow;
    *status = 1;
    return c;
}

// Samples beyond full scale (|x| > 1) in a buffer, and the largest |x|. One read-only pass.
static inline UINT32 countOvers(const float *buf, UINT32 n, float *maxAbs) {
    UINT32 overs = 0; float mx = *maxAbs;
    for (UINT32 i = 0; i < n; i++) {
        float a = fabsf(buf[i]);
        overs += a > 1.0f;
        mx = a > mx ? a : mx;
    }
    *maxAbs = mx;
    return overs;
}

static inline void runChain(Chain *c, float *buf, UINT32 frames, int nch) {
    int ch = nch < MAXCH ? nch : MAXCH;
    for (int k = 0; k < c->n; k++) {
        const Stage s = c->s[k];
        for (int j = 0; j < ch; j++) {
            double z1 = c->z[k][j][0], z2 = c->z[k][j][1];
            float *x = buf + j;
            for (UINT32 i = 0; i < frames; i++, x += nch) {
                double in = *x, y = s.b0 * in + z1;
                z1 = s.b1 * in - s.a1 * y + z2;
                z2 = s.b2 * in - s.a2 * y;
                *x = (float)y;
            }
            if (!isfinite(z1) || !isfinite(z2)) z1 = z2 = 0;   // never latch a blow-up
            c->z[k][j][0] = z1; c->z[k][j][1] = z2;
        }
    }
    if (c->gain != 1.0) {
        float g = (float)c->gain;
        for (UINT32 i = 0, n = frames * nch; i < n; i++) buf[i] *= g;
    }
}

// ---------------------------------------------------------------- the APO object
class AfxApo : public IAudioProcessingObject,
               public IAudioProcessingObjectRT,
               public IAudioProcessingObjectConfiguration,
               public IAudioSystemEffects2 {
    volatile LONG m_ref = 1;
    bool m_locked = false;
    double m_fs = 48000;
    int m_nch = 2;
    UINT32 m_maxFrames = 0;
    float *m_tmp = NULL;

    Chain *m_active = NULL;              // owned by the audio thread
    Chain *volatile m_pending = NULL;    // config thread -> audio thread
    Chain *volatile m_retired = NULL;    // audio thread -> config thread (to free)

    HANDLE m_thread = NULL, m_stop = NULL;
    DWORD m_tid = 0;
    FILETIME m_cfgTime = {0, 0};         // version of the config in use (the watcher starts from it)
    // clip meter: written by the audio thread only, read by the watcher (aligned 64/32-bit = atomic)
    volatile LONG64 m_oversOut = 0, m_oversIn = 0;
    volatile float m_peakOut = 0;        // largest |sample| after the EQ since lock
    LONG64 m_lockMs = 0;                 // unix ms of the lock: a new stream = counters start again
    DWORD m_cfgSize = 0xFFFFFFFF;

    // COM aggregation: the audio engine creates every APO inside its own outer object.
    // m_inner is the non-delegating IUnknown (owns our lifetime); the IUnknown methods of all the
    // APO interfaces delegate to m_outer (the engine's object, or m_inner when not aggregated).
    struct Inner : public IUnknown {
        AfxApo *self;
        STDMETHODIMP QueryInterface(REFIID riid, void **ppv) override { return self->innerQI(riid, ppv); }
        STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&self->m_ref); }
        STDMETHODIMP_(ULONG) Release() override {
            LONG r = InterlockedDecrement(&self->m_ref);
            if (r == 0) { AfxApo *s = self; s->~AfxApo(); HeapFree(GetProcessHeap(), 0, s); }
            return r;
        }
    } m_inner;
    IUnknown *m_outer;

public:
    explicit AfxApo(IUnknown *outer) {
        m_inner.self = this;
        m_outer = outer ? outer : &m_inner;
        InterlockedIncrement(&g_objects);
        LOG_DBG("instance created (%s)", outer ? "aggregated" : "standalone");
    }
    virtual ~AfxApo() {
        stopWatcher();
        freeChains();
        InterlockedDecrement(&g_objects);
    }
    IUnknown *inner() { return &m_inner; }

    HRESULT innerQI(REFIID riid, void **ppv) {
        if (!ppv) return E_POINTER;
        if (riid == IID_IUnknown) { *ppv = &m_inner; m_inner.AddRef(); return S_OK; }
        if (riid == IID_IAudioProcessingObject_) *ppv = static_cast<IAudioProcessingObject *>(this);
        else if (riid == IID_IAudioProcessingObjectRT_) *ppv = static_cast<IAudioProcessingObjectRT *>(this);
        else if (riid == IID_IAudioProcessingObjectConfiguration_) *ppv = static_cast<IAudioProcessingObjectConfiguration *>(this);
        else if (riid == IID_IAudioSystemEffects_ || riid == IID_IAudioSystemEffects2_) *ppv = static_cast<IAudioSystemEffects2 *>(this);
        else {
            *ppv = NULL;
            LOG_DBG("QI %s -> E_NOINTERFACE", GuidS(riid).b);
            return E_NOINTERFACE;
        }
        ((IUnknown *)*ppv)->AddRef();   // through the delegating AddRef (outer), per COM rules
        return S_OK;
    }

    // Delegating IUnknown (shared by all APO interfaces)
    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) override { return m_outer->QueryInterface(riid, ppv); }
    STDMETHODIMP_(ULONG) AddRef() override { return m_outer->AddRef(); }
    STDMETHODIMP_(ULONG) Release() override { return m_outer->Release(); }

    // IAudioProcessingObject
    STDMETHODIMP Reset() override { return S_OK; }
    STDMETHODIMP GetLatency(HNSTIME *t) override { if (!t) return E_POINTER; *t = 0; return S_OK; }
    STDMETHODIMP GetRegistrationProperties(APO_REG_PROPERTIES_ **pp) override {
        if (!pp) return E_POINTER;
        APO_REG_PROPERTIES_ *r = (APO_REG_PROPERTIES_ *)CoTaskMemAlloc(sizeof(APO_REG_PROPERTIES_));
        if (!r) return E_OUTOFMEMORY;
        ZeroMemory(r, sizeof *r);
        r->clsid = CLSID_AfxApo;
        r->Flags = APO_FLAG_DEFAULT_ | APO_FLAG_INPLACE_;
        lstrcpynW(r->szFriendlyName, L"AudioFilter EQ", 256);
        lstrcpynW(r->szCopyrightInfo, L"local build", 256);
        r->u32MajorVersion = 1; r->u32MinorVersion = 0;
        r->u32MinInputConnections = r->u32MaxInputConnections = 1;
        r->u32MinOutputConnections = r->u32MaxOutputConnections = 1;
        r->u32MaxInstances = 0xFFFFFFFF;
        r->u32NumAPOInterfaces = 1;
        r->iidAPOInterfaceList[0] = IID_IAudioProcessingObject_;
        *pp = r;
        LOG_DBG("GetRegistrationProperties");
        return S_OK;
    }
    STDMETHODIMP Initialize(UINT32 cb, BYTE *) override { LOG_DBG("Initialize cb=%u", cb); return S_OK; }
    static void fmtDesc(IAudioMediaType *t, char *out, size_t n) {
        const WAVEFORMATEX *w = t ? t->GetAudioFormat() : NULL;
        if (!w) { lstrcpynA(out, "null", (int)n); return; }
        const char *kind = w->wFormatTag == WAVE_FORMAT_IEEE_FLOAT ? "float" : w->wFormatTag == WAVE_FORMAT_PCM ? "pcm" : "?";
        if (w->wFormatTag == WAVE_FORMAT_EXTENSIBLE && w->cbSize >= 22)
            kind = ((const WAVEFORMATEXTENSIBLE *)w)->SubFormat == SUBTYPE_IEEE_FLOAT_ ? "ext-float" : "ext-pcm";
        _snprintf(out, n, "%s %ubit %uch %luHz", kind, w->wBitsPerSample, w->nChannels, w->nSamplesPerSec);
    }
    struct FmtS { char b[96]; explicit FmtS(IAudioMediaType *t) { fmtDesc(t, b, sizeof b); } };   // FmtS(x).b in a LOG_*

    static bool isFloat32(IAudioMediaType *t) {
        if (!t) return false;
        const WAVEFORMATEX *w = t->GetAudioFormat();
        if (!w || w->wBitsPerSample != 32) return false;
        if (w->wFormatTag == WAVE_FORMAT_IEEE_FLOAT) return true;
        if (w->wFormatTag == WAVE_FORMAT_EXTENSIBLE && w->cbSize >= 22)
            return ((const WAVEFORMATEXTENSIBLE *)w)->SubFormat == SUBTYPE_IEEE_FLOAT_;
        return false;
    }
    HRESULT formatCheck(IAudioMediaType *opposite, IAudioMediaType *req, IAudioMediaType **out) {
        if (!req || !out) return E_POINTER;
        *out = NULL;
        if (isFloat32(req)) {
            bool same = true;
            if (opposite) {
                const WAVEFORMATEX *a = opposite->GetAudioFormat(), *b = req->GetAudioFormat();
                same = a && b && a->nChannels == b->nChannels && a->nSamplesPerSec == b->nSamplesPerSec;
            }
            if (same) { req->AddRef(); *out = req; return S_OK; }
        }
        if (opposite && isFloat32(opposite)) { opposite->AddRef(); *out = opposite; return S_FALSE; }
        return APOERR_FORMAT_NOT_SUPPORTED;
    }
    HRESULT formatLogged(const char *dir, IAudioMediaType *o, IAudioMediaType *r, IAudioMediaType **s) {
        HRESULT hr = formatCheck(o, r, s);
        if (hr == S_OK) {
            LOG_DBG("Is%sFormatSupported opposite=[%s] requested=[%s] -> ok", dir, FmtS(o).b, FmtS(r).b);
            return hr;
        }
        char a[96], b[96]; fmtDesc(o, a, sizeof a); fmtDesc(r, b, sizeof b);
        LOG_ERR("Is%sFormatSupported opposite=[%s] requested=[%s] -> %08lX", dir, a, b, hr);
        return hr;
    }
    STDMETHODIMP IsInputFormatSupported(IAudioMediaType *o, IAudioMediaType *r, IAudioMediaType **s) override { return formatLogged("Input", o, r, s); }
    STDMETHODIMP IsOutputFormatSupported(IAudioMediaType *o, IAudioMediaType *r, IAudioMediaType **s) override { return formatLogged("Output", o, r, s); }
    STDMETHODIMP GetInputChannelCount(UINT32 *n) override { if (!n) return E_POINTER; *n = m_nch; LOG_DBG("GetInputChannelCount -> %d", m_nch); return S_OK; }

    // IAudioProcessingObjectConfiguration
    STDMETHODIMP LockForProcess(UINT32 nIn, APO_CONNECTION_DESCRIPTOR_ **in, UINT32 nOut,
                                APO_CONNECTION_DESCRIPTOR_ **out) override {
        LOG_DBG("LockForProcess nIn=%u nOut=%u", nIn, nOut);
        if (m_locked) { LOG_ERR("LockForProcess: already locked"); return APOERR_APO_LOCKED; }
        if (nIn != 1 || nOut != 1 || !in || !out || !in[0] || !in[0]->pFormat) { LOG_ERR("LockForProcess: bad connections"); return E_INVALIDARG; }
        if (!isFloat32(in[0]->pFormat)) { LOG_ERR("LockForProcess: not float32 [%s]", FmtS(in[0]->pFormat).b); return APOERR_FORMAT_NOT_SUPPORTED; }
        const WAVEFORMATEX *w = in[0]->pFormat->GetAudioFormat();
        m_fs = w->nSamplesPerSec;
        m_nch = w->nChannels;
        m_maxFrames = in[0]->u32MaxFrameCount > out[0]->u32MaxFrameCount ? in[0]->u32MaxFrameCount : out[0]->u32MaxFrameCount;
        m_tmp = (float *)HeapAlloc(GetProcessHeap(), 0, (SIZE_T)m_maxFrames * m_nch * sizeof(float) + 64);
        if (!m_tmp) return E_OUTOFMEMORY;
        LOG_INFO("lock: %.0f Hz, %d ch, max %u frames", m_fs, m_nch, m_maxFrames);
        // Load the EQ before the first buffer: every stream start (play after pause) locks again, and
        // waiting for the watcher let ~50 ms through unfiltered, then switched the EQ in - a glitch.
        m_cfgTime.dwLowDateTime = m_cfgTime.dwHighDateTime = 0; m_cfgSize = 0xFFFFFFFF;
        m_oversOut = m_oversIn = 0; m_peakOut = 0;
        FILETIME now; GetSystemTimeAsFileTime(&now);
        m_lockMs = (LONG64)((((ULONGLONG)now.dwHighDateTime << 32) | now.dwLowDateTime) / 10000 - 11644473600000ULL);
        int bypass = 0, status = 0;
        m_active = readConfig(m_fs, &m_cfgTime, &m_cfgSize, &bypass, &status);
        if (m_active) LOG_INFO("config loaded: %d biquads, gain %.2f dB%s (at lock)", m_active->n, 20 * log10(m_active->gain), bypass ? ", BYPASS" : "");
        else LOG_INFO("no config at lock (%s) - the watcher keeps trying", status == -1 ? "file missing" : "unreadable");
        m_locked = true;
        startWatcher();
        return S_OK;
    }
    STDMETHODIMP UnlockForProcess() override {
        if (!m_locked) return APOERR_ALREADY_UNLOCKED;
        stopWatcher();
        freeChains();
        if (m_tmp) { HeapFree(GetProcessHeap(), 0, m_tmp); m_tmp = NULL; }
        m_locked = false;
        LOG_INFO("unlock");
        return S_OK;
    }

    // IAudioSystemEffects2
    STDMETHODIMP GetEffectsList(GUID **ids, UINT *n, HANDLE) override {
        if (!ids || !n) return E_POINTER;
        *ids = NULL; *n = 0;
        return S_OK;
    }

    // IAudioProcessingObjectRT
    STDMETHODIMP_(UINT32) CalcInputFrames(UINT32 n) override { return n; }
    STDMETHODIMP_(UINT32) CalcOutputFrames(UINT32 n) override { return n; }

    STDMETHODIMP_(void) APOProcess(UINT32 nIn, APO_CONNECTION_PROPERTY **in, UINT32 nOut,
                                   APO_CONNECTION_PROPERTY **out) override {
        if (nIn < 1 || nOut < 1) return;
        APO_CONNECTION_PROPERTY *ip = in[0], *op = out[0];
        UINT32 frames = ip->u32ValidFrameCount;
        float *src = (float *)ip->pBuffer, *dst = (float *)op->pBuffer;
        op->u32ValidFrameCount = frames;
        op->u32BufferFlags = ip->u32BufferFlags;
        if (frames > m_maxFrames) frames = m_maxFrames;
        if (dst != src) CopyMemory(dst, src, (SIZE_T)frames * m_nch * sizeof(float));
        if (ip->u32BufferFlags == BUFFER_SILENT) {
            // Feed real zeros so filter tails decay naturally.
            ZeroMemory(dst, (SIZE_T)frames * m_nch * sizeof(float));
        }

        unsigned csr = _mm_getcsr();
        _mm_setcsr(csr | 0x8040);   // flush denormals to zero (FTZ | DAZ)

        Chain *next = NULL;
        if (m_retired == NULL) next = (Chain *)InterlockedExchangePointer((PVOID volatile *)&m_pending, NULL);
        // clip meter, only while the EQ does something (flat / bypass stays at zero cost)
        Chain *will = next ? next : m_active;
        bool meter = will && (will->n || will->gain != 1.0) && ip->u32BufferFlags != BUFFER_SILENT;
        float peakIn = 0;
        if (meter) m_oversIn += countOvers(dst, frames * m_nch, &peakIn);
        if (next) {
            Chain *old = m_active;
            if (old) {
                // Carry filter state over where the stages line up, then crossfade.
                int n = old->n < next->n ? old->n : next->n;
                for (int k = 0; k < n; k++) CopyMemory(next->z[k], old->z[k], sizeof next->z[k]);
                SIZE_T bytes = (SIZE_T)frames * m_nch * sizeof(float);
                CopyMemory(m_tmp, dst, bytes);
                runChain(old, dst, frames, m_nch);
                runChain(next, m_tmp, frames, m_nch);
                float inv = frames > 1 ? 1.0f / (frames - 1) : 1.0f;
                for (UINT32 i = 0; i < frames; i++) {
                    float t = i * inv;
                    float *a = dst + (SIZE_T)i * m_nch, *b = m_tmp + (SIZE_T)i * m_nch;
                    for (int j = 0; j < m_nch; j++) a[j] += (b[j] - a[j]) * t;
                }
                m_active = next;
                InterlockedExchangePointer((PVOID volatile *)&m_retired, old);
            } else {
                // first chain while playing (no config at lock): fade in from the dry signal, no step
                SIZE_T bytes = (SIZE_T)frames * m_nch * sizeof(float);
                CopyMemory(m_tmp, dst, bytes);
                runChain(next, m_tmp, frames, m_nch);
                float inv = frames > 1 ? 1.0f / (frames - 1) : 1.0f;
                for (UINT32 i = 0; i < frames; i++) {
                    float t = i * inv;
                    float *a = dst + (SIZE_T)i * m_nch, *b = m_tmp + (SIZE_T)i * m_nch;
                    for (int j = 0; j < m_nch; j++) a[j] += (b[j] - a[j]) * t;
                }
                m_active = next;
            }
        } else if (m_active) {
            runChain(m_active, dst, frames, m_nch);
        }
        _mm_setcsr(csr);
        if (meter) {
            float peak = m_peakOut;
            m_oversOut += countOvers(dst, frames * m_nch, &peak);
            m_peakOut = peak;
        }
        if (m_active && (m_active->n || m_active->gain != 1.0)) op->u32BufferFlags = BUFFER_VALID;
    }

private:
    void freeChains() {
        Chain *c;
        if ((c = (Chain *)InterlockedExchangePointer((PVOID volatile *)&m_pending, NULL))) HeapFree(GetProcessHeap(), 0, c);
        if ((c = (Chain *)InterlockedExchangePointer((PVOID volatile *)&m_retired, NULL))) HeapFree(GetProcessHeap(), 0, c);
        if (m_active) { HeapFree(GetProcessHeap(), 0, m_active); m_active = NULL; }
    }

    void startWatcher() {
        m_stop = CreateEventW(NULL, TRUE, FALSE, NULL);
        m_inner.AddRef();   // the thread keeps our object (not the engine's) alive
        InterlockedIncrement(&g_locks);
        m_thread = CreateThread(NULL, 0, watcherMain, this, 0, &m_tid);
        if (!m_thread) { InterlockedDecrement(&g_locks); m_inner.Release(); }
    }
    void stopWatcher() {
        if (m_thread) {
            SetEvent(m_stop);
            if (GetCurrentThreadId() != m_tid) WaitForSingleObject(m_thread, 5000);   // never wait on ourselves
            CloseHandle(m_thread);
            m_thread = NULL;
        }
        if (m_stop) { CloseHandle(m_stop); m_stop = NULL; }
    }

    void writeStats(LONG64 overOut, LONG64 overIn) {
        WCHAR tmp[MAX_PATH + 8];
        lstrcpynW(tmp, g_statsPath, MAX_PATH); lstrcatW(tmp, L".tmp");
        HANDLE h = CreateFileW(tmp, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
        if (h == INVALID_HANDLE_VALUE) return;
        float pk = m_peakOut;
        char buf[256];
        int n = _snprintf(buf, sizeof buf, "lock %lld\noversout %lld\noversin %lld\npeakout %.2f\nrate %.0f\nchannels %d\n",
                          m_lockMs, overOut, overIn, pk > 0 ? 20 * log10(pk) : -200.0, m_fs, m_nch);
        DWORD w; WriteFile(h, buf, n, &w, NULL);
        CloseHandle(h);
        MoveFileExW(tmp, g_statsPath, MOVEFILE_REPLACE_EXISTING);   // readers never see half a file
    }

    static DWORD WINAPI watcherMain(LPVOID arg) {
        AfxApo *self = (AfxApo *)arg;
        FILETIME lastWrite = self->m_cfgTime;    // what LockForProcess already loaded
        DWORD lastSize = self->m_cfgSize;
        bool missingLogged = false;
        LONG64 statsOut = -1, statsIn = -1;
        DWORD statsTick = 0;
        while (WaitForSingleObject(self->m_stop, 50) == WAIT_TIMEOUT) {
            Chain *r = (Chain *)InterlockedExchangePointer((PVOID volatile *)&self->m_retired, NULL);
            if (r) HeapFree(GetProcessHeap(), 0, r);

            // clip stats: at the start of a stream, then at most once a second and only when they change
            LONG64 o = self->m_oversOut, i = self->m_oversIn;
            if ((o != statsOut || i != statsIn) && (statsOut < 0 || GetTickCount() - statsTick >= 1000)) {
                self->writeStats(o, i);
                statsOut = o; statsIn = i; statsTick = GetTickCount();
            }

            int bypass = 0, status = 0;
            Chain *c = readConfig(self->m_fs, &lastWrite, &lastSize, &bypass, &status);
            if (status == -1) {
                if (!missingLogged) { LOG_INFO("config not found (bypass)"); missingLogged = true; }
                continue;
            }
            missingLogged = false;
            if (!c) continue;                          // unchanged, or try again next tick
            Chain *prev = (Chain *)InterlockedExchangePointer((PVOID volatile *)&self->m_pending, c);
            if (prev) HeapFree(GetProcessHeap(), 0, prev);   // never picked up, superseded
            LOG_INFO("config loaded: %d biquads, gain %.2f dB%s", c->n, 20 * log10(c->gain), bypass ? ", BYPASS" : "");
        }
        Chain *r = (Chain *)InterlockedExchangePointer((PVOID volatile *)&self->m_retired, NULL);
        if (r) HeapFree(GetProcessHeap(), 0, r);
        InterlockedDecrement(&g_locks);
        self->m_inner.Release();
        return 0;
    }
};

// ---------------------------------------------------------------- class factory + exports
class Factory : public IClassFactory {
public:
    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) override {
        if (!ppv) return E_POINTER;
        if (riid == IID_IUnknown || riid == IID_IClassFactory) { *ppv = this; LOG_DBG("factory QI %s -> ok", GuidS(riid).b); return S_OK; }
        LOG_DBG("factory QI %s -> E_NOINTERFACE", GuidS(riid).b);
        *ppv = NULL; return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return 2; }
    STDMETHODIMP_(ULONG) Release() override { return 1; }
    STDMETHODIMP CreateInstance(IUnknown *outer, REFIID riid, void **ppv) override {
        LOG_DBG("CreateInstance outer=%p riid=%s", outer, GuidS(riid).b);
        if (!ppv) return E_POINTER;
        *ppv = NULL;
        if (outer && riid != IID_IUnknown) return CLASS_E_NOAGGREGATION;   // COM rule
        void *mem = HeapAlloc(GetProcessHeap(), 0, sizeof(AfxApo));
        if (!mem) return E_OUTOFMEMORY;
        AfxApo *a = new (mem) AfxApo(outer);      // inner ref = 1
        HRESULT hr = a->innerQI(riid, ppv);       // IID_IUnknown -> inner (ref 2); else via outer==inner
        a->inner()->Release();                    // drop the construction ref
        if (FAILED(hr)) LOG_ERR("CreateInstance -> %08lX", hr); else LOG_DBG("CreateInstance -> ok");
        return hr;
    }
    STDMETHODIMP LockServer(BOOL lock) override {
        if (lock) InterlockedIncrement(&g_locks); else InterlockedDecrement(&g_locks);
        return S_OK;
    }
};
static Factory g_factory;

extern "C" {
__declspec(dllexport) HRESULT __stdcall DllGetClassObject(REFCLSID clsid, REFIID riid, void **ppv) {
    if (!ppv) return E_POINTER;
    *ppv = NULL;
    if (clsid != CLSID_AfxApo) { LOG_ERR("DllGetClassObject: unknown CLSID %s", GuidS(clsid).b); return CLASS_E_CLASSNOTAVAILABLE; }
    LOG_DBG("DllGetClassObject riid=%s", GuidS(riid).b);
    return g_factory.QueryInterface(riid, ppv);
}
__declspec(dllexport) HRESULT __stdcall DllCanUnloadNow() {
    return (g_objects == 0 && g_locks == 0) ? S_OK : S_FALSE;
}
// Test hook: point the DLL at another config / log file (used only by the offline test host).
__declspec(dllexport) void __stdcall AfxSetPaths(const WCHAR *cfg, const WCHAR *log) {
    if (cfg) {
        lstrcpynW(g_cfgPath, cfg, MAX_PATH);
        lstrcpynW(g_statsPath, cfg, MAX_PATH);                     // stats.txt in the config's folder
        WCHAR *slash = wcsrchr(g_statsPath, L'\\');
        if (slash && (slash - g_statsPath) + 10 < MAX_PATH) lstrcpyW(slash + 1, L"stats.txt");
    }
    if (log) lstrcpynW(g_logPath, log, MAX_PATH);
}
BOOL WINAPI DllMain(HINSTANCE h, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        g_module = h; DisableThreadLibraryCalls(h);
        char exe[MAX_PATH] = "?"; GetModuleFileNameA(NULL, exe, MAX_PATH);
        LOG_INFO("DLL loaded into %s", exe);
    }
    return TRUE;
}
}
