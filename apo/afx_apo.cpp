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
//     peak 62 -6 9.8 L            optional channel: L or R = that speaker only (default: all channels)
//
// Real-time rules: APOProcess never allocates, locks or does I/O. A background thread watches
// the file, builds a new filter chain and hands it over with an atomic pointer swap; the audio
// thread crossfades old -> new over one buffer so changes are click-free.

// Engine version: bump with every behaviour change. spectrum.py reads the marker "AFX_VERSION=x.y;" straight from the
// DLL file (no need for it to be running). History: 1.0 biquads, 1.1 L/R bands, 1.2 FIR, 1.3 PFFFT, 1.4 latency
// reported to Windows, 1.5 config file watch (no polling).
#define AFX_VERSION "1.5"
#ifdef AFX_ENGINE_ONLY          // foo_spectrum_eq includes this file for the EQ engine only (no APO / COM part)
#include <windows.h>
#else
#include "apo_defs.h"
#endif
#include <math.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <xmmintrin.h>
#define PFFFT_STATIC_DEFINE
#include "pffft.h"           // third_party/pffft (BSD-like licence): SSE real FFT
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

struct Stage { double b0, b1, b2, a1, a2; unsigned mask; };   // mask: bit j = runs on channel j

// FIR convolution (room correction filters from a WAV file per speaker), uniformly partitioned
// overlap-save: blocks of FIR_B samples, FFT size 2*FIR_B, latency FIR_B samples (5.3 ms at 48 kHz).
// When any channel has a filter, every channel goes through the block delay so they stay aligned.
// FFTs: PFFFT real transforms; spectra stay in its internal ("unordered") layout, FIR_SPEC floats each.
#ifndef AFX_FIR_MAXTAPS
#define AFX_FIR_MAXTAPS 32768     // foo_spectrum_eq uses more: 192 kHz copies of the filters are 4x longer
#endif
enum { FIR_B = 256, FIR_N = 2 * FIR_B, FIR_SPEC = FIR_N, FIR_MAXTAPS = AFX_FIR_MAXTAPS, FIR_HIST = FIR_MAXTAPS / FIR_B };
struct FirCh {
    int P;                       // partitions of this channel's filter (0 = delay only)
    float *H;                    // P x FIR_SPEC (PFFFT layout), scaled by 1/FIR_N; 16-byte aligned
    float *fdl;                  // FIR_HIST x FIR_SPEC: spectra of the last input blocks (ring), kept at
                                 // full length whatever P is, so a longer filter loaded later has its history
    alignas(16) float in[FIR_N]; // previous block | block being filled
    alignas(16) float out[FIR_B];// output of the last block, read out while the next one fills
};
struct Fir {
    int pos;                     // fill position in the current block
    unsigned long long cnt;      // blocks done (ring position = cnt % FIR_HIST)
    int taps[MAXCH];
    int lead[MAXCH];             // where the filter's main peak sits (samples): its delay for the mids / treble
    FirCh ch[MAXCH];
    PFFFT_Setup *setup;          // read-only twiddles for N = FIR_N
    float *X, *acc, *work;       // FIR_N floats each, aligned (audio thread)
};

struct Chain {
    int n;                       // number of biquads (0 = bypass)
    double gain;                 // linear output gain
    Fir *fir;                    // NULL = no FIR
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
        if (design(c->s[c->n], type, f, 0, q, fs)) c->s[c->n++].mask = ~0u;
    }
}

// ---------------------------------------------------------------- FIR
static void *heapZ(SIZE_T n) { return HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, n); }
static void heapF(void *p) { if (p) HeapFree(GetProcessHeap(), 0, p); }

static float *alignedZ(SIZE_T floats) {
    float *p = (float *)pffft_aligned_malloc(floats * sizeof(float));
    if (p) ZeroMemory(p, floats * sizeof(float));
    return p;
}

static void firFree(Fir *f) {
    if (!f) return;
    for (int j = 0; j < MAXCH; j++) { pffft_aligned_free(f->ch[j].H); pffft_aligned_free(f->ch[j].fdl); }
    pffft_aligned_free(f->X); pffft_aligned_free(f->acc); pffft_aligned_free(f->work);
    if (f->setup) pffft_destroy_setup(f->setup);
    heapF(f);
}

static void freeChain(Chain *c) {
    if (!c) return;
    firFree(c->fir);
    heapF(c);
}

static bool firHist(FirCh &c) {
    if (!c.fdl) c.fdl = alignedZ((SIZE_T)FIR_HIST * FIR_SPEC);
    return c.fdl != NULL;
}

static Fir *firNew() {
    Fir *f = (Fir *)heapZ(sizeof(Fir));
    if (!f) return NULL;
    f->setup = pffft_new_setup(FIR_N, PFFFT_REAL);
    f->X = alignedZ(FIR_N); f->acc = alignedZ(FIR_N); f->work = alignedZ(FIR_N);
    if (!f->setup || !f->X || !f->acc || !f->work || !firHist(f->ch[0]) || !firHist(f->ch[1])) { firFree(f); return NULL; }
    return f;
}

// Mono WAV (float32 or 16/24/32-bit PCM; other channels ignored) -> heap array of taps. NULL on error.
static float *wavLoad(const WCHAR *path, int fs, int *n, char *why, int whyLen) {
    HANDLE h = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL, OPEN_EXISTING, 0, NULL);
    if (h == INVALID_HANDLE_VALUE) { _snprintf(why, whyLen, "can't open"); return NULL; }
    LARGE_INTEGER sz; GetFileSizeEx(h, &sz);
    if (sz.QuadPart < 44 || sz.QuadPart > 64 * 1024 * 1024) { CloseHandle(h); _snprintf(why, whyLen, "bad size"); return NULL; }
    BYTE *d = (BYTE *)HeapAlloc(GetProcessHeap(), 0, (SIZE_T)sz.QuadPart);
    DWORD got = 0;
    BOOL ok = d && ReadFile(h, d, (DWORD)sz.QuadPart, &got, NULL) && got == (DWORD)sz.QuadPart;
    CloseHandle(h);
    if (!ok || memcmp(d, "RIFF", 4) || memcmp(d + 8, "WAVE", 4)) { heapF(d); _snprintf(why, whyLen, "not a WAV"); return NULL; }
    int fmt = 0, chans = 0, rate = 0, bitsPs = 0; const BYTE *data = NULL; DWORD dataLen = 0;
    for (DWORD p = 12; p + 8 <= got;) {
        DWORD len = *(const DWORD *)(d + p + 4);
        if (p + 8 + len > got) len = got - p - 8;
        if (!memcmp(d + p, "fmt ", 4) && len >= 16) {
            fmt = *(const WORD *)(d + p + 8); chans = *(const WORD *)(d + p + 10);
            rate = *(const DWORD *)(d + p + 12); bitsPs = *(const WORD *)(d + p + 22);
            if (fmt == 0xFFFE && len >= 26) fmt = *(const WORD *)(d + p + 32);   // extensible: sub-format
        } else if (!memcmp(d + p, "data", 4)) { data = d + p + 8; dataLen = len; }
        p += 8 + len + (len & 1);
    }
    float *t = NULL;
    int bps = bitsPs / 8, frame = bps * chans;
    if (!data || chans < 1 || !(fmt == 3 && bitsPs == 32) && !(fmt == 1 && (bitsPs == 16 || bitsPs == 24 || bitsPs == 32)))
        _snprintf(why, whyLen, "unsupported format %d/%d bit", fmt, bitsPs);
    else if (rate != fs) _snprintf(why, whyLen, "made for %d Hz, stream is %d Hz", rate, fs);
    else {
        int count = (int)(dataLen / frame);
        if (count > FIR_MAXTAPS) { LOG_ERR("FIR: %d taps, only the first %d are used", count, (int)FIR_MAXTAPS); count = FIR_MAXTAPS; }
        if (count < 1) _snprintf(why, whyLen, "empty");
        else if ((t = (float *)HeapAlloc(GetProcessHeap(), 0, count * sizeof(float)))) {
            for (int i = 0; i < count; i++) {
                const BYTE *s = data + (SIZE_T)i * frame;
                if (fmt == 3) t[i] = *(const float *)s;
                else if (bitsPs == 16) t[i] = *(const short *)s / 32768.0f;
                else if (bitsPs == 24) t[i] = (float)((int)((unsigned)s[0] << 8 | (unsigned)s[1] << 16 | (unsigned)s[2] << 24) >> 8) / 8388608.0f;
                else t[i] = (float)(*(const int *)s / 2147483648.0);
                if (!isfinite(t[i])) t[i] = 0;
            }
            *n = count;
        }
    }
    heapF(d);
    return t;
}

// Load one filter into channel j: partition it and take each partition's spectrum. Not real-time.
static bool firSet(Fir *f, int j, const float *h, int n) {
    int P = (n + FIR_B - 1) / FIR_B;
    FirCh &c = f->ch[j];
    c.H = alignedZ((SIZE_T)P * FIR_SPEC);
    if (!c.H || !firHist(c)) { pffft_aligned_free(c.H); c.H = NULL; return false; }
    for (int k = 0; k < P; k++) {
        ZeroMemory(f->X, FIR_N * sizeof(float));
        for (int i = 0; i < FIR_B && k * FIR_B + i < n; i++) f->X[i] = h[k * FIR_B + i] / (float)FIR_N;
        pffft_transform(f->setup, f->X, c.H + (SIZE_T)k * FIR_SPEC, f->work, PFFFT_FORWARD);
    }
    c.P = P;
    f->taps[j] = n;
    int pk = 0;
    for (int i = 1; i < n; i++) if (fabsf(h[i]) > fabsf(h[pk])) pk = i;
    f->lead[j] = pk;
    return true;
}

static void firConvolve(Fir *f, FirCh &c, unsigned long long newest);

// One block for channel c: in[] holds previous | current block -> out[] = the current block filtered.
static void firBlock(Fir *f, FirCh &c) {
    unsigned slot = (unsigned)(f->cnt % FIR_HIST);
    pffft_transform(f->setup, c.in, c.fdl + (SIZE_T)slot * FIR_SPEC, f->work, PFFFT_FORWARD);
    if (!c.P) { CopyMemory(c.out, c.in + FIR_B, FIR_B * sizeof(float)); return; }   // history only: plain delay
    firConvolve(f, c, f->cnt);
}

// out[] = the filter applied to the input history whose newest block is ring entry 'newest'.
static void firConvolve(Fir *f, FirCh &c, unsigned long long newest) {
    float *acc = f->acc, *X = f->X;
    ZeroMemory(acc, FIR_N * sizeof(float));
    for (int k = 0; k < c.P; k++) {
        unsigned s = (unsigned)((newest + FIR_HIST - k) % FIR_HIST);
        pffft_zconvolve_accumulate(f->setup, c.fdl + (SIZE_T)s * FIR_SPEC, c.H + (SIZE_T)k * FIR_SPEC, acc, 1.0f);
    }
    pffft_transform(f->setup, acc, X, f->work, PFFFT_BACKWARD);
    for (int i = 0; i < FIR_B; i++) {
        float y = X[FIR_B + i];
        c.out[i] = isfinite(y) ? y : 0.0f;
    }
}

static inline void runFir(Fir *f, float *buf, UINT32 frames, int nch) {
    int ch = nch < MAXCH ? nch : MAXCH;
    for (UINT32 i = 0; i < frames; i++) {
        float *x = buf + (SIZE_T)i * nch;
        for (int j = 0; j < ch; j++) { f->ch[j].in[FIR_B + f->pos] = x[j]; x[j] = f->ch[j].out[f->pos]; }
        if (++f->pos == FIR_B) {
            for (int j = 0; j < ch; j++) {
                FirCh &c = f->ch[j];
                if (c.fdl) firBlock(f, c);
                else CopyMemory(c.out, c.in + FIR_B, FIR_B * sizeof(float));   // no filter, no history: same delay
                CopyMemory(c.in, c.in + FIR_B, FIR_B * sizeof(float));
            }
            f->cnt++;
            f->pos = 0;
        }
    }
}

// A new FIR set takes over the input history of the old one (block position, input spectra), so a
// config change between two FIR setups doesn't restart the filters from silence.
static void firTakeOver(Fir *to, const Fir *from) {
    to->pos = from->pos; to->cnt = from->cnt;
    for (int j = 0; j < MAXCH; j++) {
        FirCh &a = to->ch[j]; const FirCh &b = from->ch[j];
        CopyMemory(a.in, b.in, sizeof a.in);
        if (a.fdl && b.fdl) CopyMemory(a.fdl, b.fdl, (SIZE_T)FIR_HIST * FIR_SPEC * sizeof(float));   // same ring positions
        // The rest of the block being played out was computed by the OLD filter: redo it with the new one,
        // else the new chain's output jumps at the next block boundary (heard as a click mid-crossfade).
        if (a.P && a.fdl && b.fdl && to->cnt) firConvolve(to, a, to->cnt - 1);
        else if (!a.P) CopyMemory(a.out, a.in, sizeof a.out);   // delay only: the previous input block
        else CopyMemory(a.out, b.out, sizeof a.out);
    }
}

static long chainLatency(const Chain *c) {
    if (!c || !c->fir) return 0;
    int m = 0;
    for (int j = 0; j < MAXCH; j++) if (c->fir->taps[j] && c->fir->lead[j] > m) m = c->fir->lead[j];
    return FIR_B + m;
}

struct FirS {
    char b[80];
    explicit FirS(const Chain *c) {
        b[0] = 0;
        if (!c || !c->fir) return;
        int n = _snprintf(b, sizeof b, ", FIR");
        for (int j = 0; j < 2; j++)
            n += _snprintf(b + n, sizeof b - n, " %s %d", j ? "R" : "L", c->fir->taps[j]);
        _snprintf(b + n, sizeof b - n, " taps, delay %ld samples", chainLatency(c));
    }
};

// Parse the config text into a fresh chain. Returns NULL on allocation failure.
static Chain *buildChain(const char *text, double fs, int *bypassOut) {
    Chain *c = (Chain *)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, sizeof(Chain));
    if (!c) return NULL;
    c->gain = 1.0;
    int bypass = 0;
    double preamp = 0;
    char firPath[MAXCH][MAX_PATH] = {{0}};               // 'fir L|R|all <path>' ({fs} = the stream's rate)
    const char *p = text;
    while (*p) {
        char line[512]; int i = 0;
        while (*p && *p != '\n' && i < 511) line[i++] = *p++;
        while (*p && *p != '\n') p++;
        if (*p) p++;
        while (i && (line[i - 1] == '\r' || line[i - 1] == ' ' || line[i - 1] == '\t')) i--;
        line[i] = 0;
        if (!strncmp(line, "fir ", 4)) {                 // before the '#' cut: a path may contain spaces
            char chn[8] = {0}; int at = 0;
            if (sscanf(line + 4, "%7s %n", chn, &at) >= 1 && at > 0) {
                const char *path = line + 4 + at;
                unsigned m = !_stricmp(chn, "L") ? 1u : !_stricmp(chn, "R") ? 2u : !_stricmp(chn, "all") ? ~0u : 0u;
                for (int j = 0; j < MAXCH; j++) {
                    if (!((m >> j) & 1u)) continue;
                    char *o = firPath[j]; int k = 0;
                    for (const char *s = path; *s && k < MAX_PATH - 8; s++) {
                        if (!strncmp(s, "{fs}", 4)) { k += _snprintf(o + k, MAX_PATH - 8 - k, "%d", (int)fs); s += 3; }
                        else o[k++] = *s;
                    }
                    o[k] = 0;
                }
            }
            continue;
        }
        char *hash = strchr(line, '#'); if (hash) *hash = 0;
        char type[32] = {0}, chan[8] = {0}; double a = 0, b = 0, q = 0;
        int got = sscanf(line, "%31s %lf %lf %lf %7s", type, &a, &b, &q, chan);
        if (got < 2) continue;
        unsigned mask = ~0u;                              // a band for one speaker only: L = ch 0, R = ch 1
        if (got >= 5) {
            if (!_stricmp(chan, "L")) mask = 1u;
            else if (!_stricmp(chan, "R")) mask = 2u;
        }
        if (got > 4) got = 4;
        if (!strcmp(type, "bypass")) bypass = a != 0;
        else if (!strcmp(type, "preamp")) preamp = a;
        else if ((!strcmp(type, "hp") || !strcmp(type, "lp")) && got >= 3) addButter(c, type, a, (int)b, fs);
        else if (got >= 4 && fabs(b) < 0.005) continue;   // 0 dB peak/shelf = no-op: skip, costs nothing
        else if (got >= 4 && c->n < MAXST && fabs(b) <= 30 && design(c->s[c->n], type, a, b, q, fs)) c->s[c->n++].mask = mask;
    }
    if (preamp < -60) preamp = -60;
    if (preamp > 12) preamp = 12;
    c->gain = pow(10.0, preamp / 20.0);
    if (bypass) { c->n = 0; c->gain = 1.0; }
    bool anyFir = false;
    for (int j = 0; j < MAXCH; j++) anyFir |= firPath[j][0] != 0;
    if (anyFir && !bypass && (c->fir = firNew())) {
        int loaded = 0;
        for (int j = 0; j < MAXCH; j++) {
            if (!firPath[j][0]) continue;
            WCHAR w[MAX_PATH];
            if (!MultiByteToWideChar(CP_UTF8, 0, firPath[j], -1, w, MAX_PATH)) continue;
            int n = 0; char why[96] = "";
            float *h = wavLoad(w, (int)fs, &n, why, sizeof why);
            if (!h) { LOG_ERR("FIR ch %d: %s: %s", j, firPath[j], why); continue; }
            if (firSet(c->fir, j, h, n)) loaded++;
            else LOG_ERR("FIR ch %d: out of memory", j);
            heapF(h);
        }
        if (!loaded) { firFree(c->fir); c->fir = NULL; }
    }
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
            if (!((s.mask >> j) & 1u)) continue;           // this band is for the other speaker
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
    if (c->fir) runFir(c->fir, buf, frames, nch);
}

#ifndef AFX_ENGINE_ONLY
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
    volatile LONG m_latency = 0;         // samples of delay of m_active (audio thread writes, GetLatency reads)
    Chain *volatile m_pending = NULL;    // config thread -> audio thread
    Chain *volatile m_retired = NULL;    // audio thread -> config thread (to free)

    HANDLE m_thread = NULL, m_stop = NULL;
    HANDLE m_wake = NULL;                // auto-reset: the audio thread wakes the watcher (chain retired / clip counts moved)
    LONG64 m_sigOut = -1, m_sigIn = -1;  // audio thread: clip counts at the last wake-up it sent
    UINT32 m_sigFrames = 0;              // audio thread: frames since then (wake-ups at most once per second of audio)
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
    // The delay this effect adds (100-ns units): 0 for biquads, the FIR block + filter lead with a FIR preset.
    // Windows adds it to the stream latency it reports, so players that use that can keep lip-sync.
    STDMETHODIMP GetLatency(HNSTIME *t) override {
        if (!t) return E_POINTER;
        *t = m_fs > 0 ? (HNSTIME)((double)m_latency / m_fs * 1e7 + 0.5) : 0;
        return S_OK;
    }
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
        m_sigOut = m_sigIn = -1; m_sigFrames = 0;
        FILETIME now; GetSystemTimeAsFileTime(&now);
        m_lockMs = (LONG64)((((ULONGLONG)now.dwHighDateTime << 32) | now.dwLowDateTime) / 10000 - 11644473600000ULL);
        int bypass = 0, status = 0;
        m_active = readConfig(m_fs, &m_cfgTime, &m_cfgSize, &bypass, &status);
        m_latency = chainLatency(m_active);
        if (m_active) LOG_INFO("config loaded: %d biquads, gain %.2f dB%s%s (at lock)", m_active->n, 20 * log10(m_active->gain), bypass ? ", BYPASS" : "", FirS(m_active).b);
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
        bool meter = will && (will->n || will->gain != 1.0 || will->fir) && ip->u32BufferFlags != BUFFER_SILENT;
        float peakIn = 0;
        if (meter) m_oversIn += countOvers(dst, frames * m_nch, &peakIn);
        if (next) {
            Chain *old = m_active;
            if (old) {
                // Carry filter state over where the stages line up, then crossfade.
                int n = old->n < next->n ? old->n : next->n;
                for (int k = 0; k < n; k++) CopyMemory(next->z[k], old->z[k], sizeof next->z[k]);
                if (old->fir && next->fir) firTakeOver(next->fir, old->fir);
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
                m_latency = chainLatency(next);
                InterlockedExchangePointer((PVOID volatile *)&m_retired, old);
                if (m_wake) SetEvent(m_wake);           // the watcher frees it (once per EQ change)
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
                m_latency = chainLatency(next);
            }
        } else if (m_active) {
            runChain(m_active, dst, frames, m_nch);
        }
        _mm_setcsr(csr);
        if (meter) {
            float peak = m_peakOut;
            m_oversOut += countOvers(dst, frames * m_nch, &peak);
            m_peakOut = peak;
            // clip stats for spectrum.py: wake the watcher when the counts moved, at most once per second of audio
            m_sigFrames += frames;
            if (m_wake && (m_oversOut != m_sigOut || m_oversIn != m_sigIn) && (m_sigOut < 0 || m_sigFrames >= (UINT32)m_fs)) {
                m_sigOut = m_oversOut; m_sigIn = m_oversIn; m_sigFrames = 0;
                SetEvent(m_wake);
            }
        }
        if (m_active && (m_active->n || m_active->gain != 1.0 || m_active->fir)) op->u32BufferFlags = BUFFER_VALID;
    }

private:
    void freeChains() {
        Chain *c;
        if ((c = (Chain *)InterlockedExchangePointer((PVOID volatile *)&m_pending, NULL))) freeChain(c);
        if ((c = (Chain *)InterlockedExchangePointer((PVOID volatile *)&m_retired, NULL))) freeChain(c);
        if (m_active) { freeChain(m_active); m_active = NULL; }
    }

    void startWatcher() {
        m_stop = CreateEventW(NULL, TRUE, FALSE, NULL);
        m_wake = CreateEventW(NULL, FALSE, FALSE, NULL);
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
        if (m_wake) { CloseHandle(m_wake); m_wake = NULL; }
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

    // No polling: the watcher sleeps until (a) Windows reports a change in the config folder (Spectrum saved
    // eq.txt), (b) the audio thread retired a chain to free, (c) the clip counts moved (stats.txt for
    // spectrum.py), or (d) stop. Timeouts only while something is in flux: clip counts still moving (one more
    // look a second later, so the final numbers land even if the audio stops), the file was mid-write (50 ms),
    // or the folder can't be watched yet (retry each second).
    static HANDLE watchFolder() {
        WCHAR dir[MAX_PATH];
        lstrcpynW(dir, g_cfgPath, MAX_PATH);
        WCHAR *slash = NULL;
        for (WCHAR *q = dir; *q; q++) if (*q == L'\\') slash = q;
        if (slash) *slash = 0;
        HANDLE h = FindFirstChangeNotificationW(dir, FALSE, FILE_NOTIFY_CHANGE_LAST_WRITE | FILE_NOTIFY_CHANGE_FILE_NAME | FILE_NOTIFY_CHANGE_SIZE);
        return h == INVALID_HANDLE_VALUE ? NULL : h;
    }

    static DWORD WINAPI watcherMain(LPVOID arg) {
        AfxApo *self = (AfxApo *)arg;
        FILETIME lastWrite = self->m_cfgTime;    // what LockForProcess already loaded
        DWORD lastSize = self->m_cfgSize;
        bool missingLogged = false, retry = false, statsMoving = false;
        LONG64 statsOut = 0, statsIn = 0;
        self->writeStats(0, 0);                  // new stream: counters start at zero
        HANDLE ch = watchFolder();
        if (!ch) LOG_ERR("can't watch the config folder - retrying every second");
        bool check = true;                       // a save between LockForProcess and here: look once now
        for (;;) {
            if (check) {
                check = false;
                int bypass = 0, status = 0;
                Chain *c = readConfig(self->m_fs, &lastWrite, &lastSize, &bypass, &status);
                retry = status == -2;            // being written / replaced: look again shortly
                if (status == -1) {
                    if (!missingLogged) { LOG_INFO("config not found (bypass)"); missingLogged = true; }
                } else missingLogged = false;
                if (c) {
                    Chain *prev = (Chain *)InterlockedExchangePointer((PVOID volatile *)&self->m_pending, c);
                    if (prev) freeChain(prev);   // never picked up, superseded
                    LOG_INFO("config loaded: %d biquads, gain %.2f dB%s%s", c->n, 20 * log10(c->gain), bypass ? ", BYPASS" : "", FirS(c).b);
                }
            }
            HANDLE hs[3] = {self->m_stop, self->m_wake, ch};
            DWORD n = ch ? 3 : 2, timeout = retry ? 50 : (statsMoving || !ch) ? 1000 : INFINITE;
            DWORD w = WaitForMultipleObjects(n, hs, FALSE, timeout);
            if (w == WAIT_OBJECT_0 || w == WAIT_FAILED) break;

            Chain *r = (Chain *)InterlockedExchangePointer((PVOID volatile *)&self->m_retired, NULL);
            if (r) freeChain(r);
            LONG64 o = self->m_oversOut, i = self->m_oversIn;
            if (o != statsOut || i != statsIn) { self->writeStats(o, i); statsOut = o; statsIn = i; statsMoving = true; }
            else if (w == WAIT_TIMEOUT) statsMoving = false;   // the follow-up found nothing new: sleep again
            // (other wake-ups - e.g. our own stats.txt write in the watched folder - leave the follow-up armed)

            if (w == WAIT_OBJECT_0 + 2) { FindNextChangeNotification(ch); check = true; }
            else if (w == WAIT_TIMEOUT && (retry || !ch)) {
                check = true;
                if (!ch && (ch = watchFolder())) LOG_INFO("watching the config folder now");
            }
        }
        if (ch) FindCloseChangeNotification(ch);
        Chain *r = (Chain *)InterlockedExchangePointer((PVOID volatile *)&self->m_retired, NULL);
        if (r) freeChain(r);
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
        LOG_INFO("DLL loaded into %s (AFX_VERSION=" AFX_VERSION ";)", exe);
    }
    return TRUE;
}
}
#endif  // AFX_ENGINE_ONLY
