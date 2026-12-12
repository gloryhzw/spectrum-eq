// Offline test host: loads afx_apo.dll in-process (no Windows audio involved), drives it the way
// audiodg does (format negotiation, LockForProcess, APOProcess every 10 ms) and measures it.
//
//   test_host <dll> <cfg> <log> sweep f1 f2 ...   -> "f gainL_dB gainR_dB" per line (stereo, 48 kHz)
//   test_host <dll> <cfg> <log> bench             -> CPU cost per second of audio
//   test_host <dll> <cfg> <log> switch            -> rewrites the config while playing, reports glitches
#include "apo_defs.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const CLSID CLSID_AfxApo =
    {0xCCA7328E, 0x7061, 0x402F, {0x86, 0x38, 0xED, 0x43, 0xD9, 0x0C, 0xA1, 0x55}};

class MediaType : public IAudioMediaType {
    WAVEFORMATEXTENSIBLE w;
    LONG ref = 1;
public:
    MediaType(int fs, int ch) {
        ZeroMemory(&w, sizeof w);
        w.Format.wFormatTag = WAVE_FORMAT_EXTENSIBLE;
        w.Format.nChannels = ch;
        w.Format.nSamplesPerSec = fs;
        w.Format.wBitsPerSample = 32;
        w.Format.nBlockAlign = 4 * ch;
        w.Format.nAvgBytesPerSec = fs * 4 * ch;
        w.Format.cbSize = 22;
        w.Samples.wValidBitsPerSample = 32;
        w.dwChannelMask = 3;
        w.SubFormat = SUBTYPE_IEEE_FLOAT_;
    }
    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) override {
        if (riid == IID_IUnknown || riid == IID_IAudioMediaType_) { *ppv = this; AddRef(); return S_OK; }
        *ppv = NULL; return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return ++ref; }
    STDMETHODIMP_(ULONG) Release() override { return --ref; }   // stack object
    STDMETHODIMP IsCompressedFormat(BOOL *p) override { *p = FALSE; return S_OK; }
    STDMETHODIMP IsEqual(IAudioMediaType *, DWORD *f) override { *f = 0; return S_OK; }
    const WAVEFORMATEX *STDMETHODCALLTYPE GetAudioFormat() override { return &w.Format; }
    STDMETHODIMP GetUncompressedAudioFormat(UNCOMPRESSEDAUDIOFORMAT_ *u) override {
        u->guidFormatType = SUBTYPE_IEEE_FLOAT_; u->dwSamplesPerFrame = w.Format.nChannels;
        u->dwBytesPerSampleContainer = 4; u->dwValidBitsPerSample = 32;
        u->fFramesPerSecond = (FLOAT)w.Format.nSamplesPerSec; u->dwChannelMask = 3; return S_OK;
    }
};

// Stand-in for the audio engine's outer object: it aggregates the APO like audiodg does.
class Outer : public IUnknown {
public:
    LONG ref = 1;
    IUnknown *inner = NULL;
    STDMETHODIMP QueryInterface(REFIID riid, void **ppv) override {
        if (riid == IID_IUnknown) { *ppv = this; AddRef(); return S_OK; }
        return inner->QueryInterface(riid, ppv);
    }
    STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&ref); }
    STDMETHODIMP_(ULONG) Release() override { return InterlockedDecrement(&ref); }
};

static void writeFile(const char *path, const char *text) {
    char tmp[MAX_PATH]; _snprintf(tmp, sizeof tmp, "%s.tmp", path);
    FILE *f = fopen(tmp, "wb"); fputs(text, f); fclose(f);
    MoveFileExA(tmp, path, MOVEFILE_REPLACE_EXISTING);
}

int main(int argc, char **argv) {
    if (argc < 5) { fprintf(stderr, "usage\n"); return 2; }
    const int FS = 48000, CH = 2, N = 480;
    CoInitializeEx(NULL, COINIT_MULTITHREADED);
    HMODULE dll = LoadLibraryA(argv[1]);
    if (!dll) { printf("LoadLibrary failed %lu\n", GetLastError()); return 1; }
    typedef HRESULT(__stdcall * GetCO)(REFCLSID, REFIID, void **);
    typedef void(__stdcall * SetP)(const WCHAR *, const WCHAR *);
    GetCO getco = (GetCO)GetProcAddress(dll, "DllGetClassObject");
    SetP setp = (SetP)GetProcAddress(dll, "AfxSetPaths");
    WCHAR wc[MAX_PATH], wl[MAX_PATH];
    MultiByteToWideChar(CP_ACP, 0, argv[2], -1, wc, MAX_PATH);
    MultiByteToWideChar(CP_ACP, 0, argv[3], -1, wl, MAX_PATH);
    setp(wc, wl);

    IClassFactory *cf = NULL;
    HRESULT hr = getco(CLSID_AfxApo, IID_IClassFactory, (void **)&cf);
    if (FAILED(hr)) { printf("DllGetClassObject %08lx\n", hr); return 1; }
    // Refused per COM rules: aggregation must ask for IUnknown
    void *bad = NULL; Outer probe;
    hr = cf->CreateInstance(&probe, IID_IAudioProcessingObject_, &bad);
    fprintf(stderr, "aggregate+non-IUnknown: %08lx (expect CLASS_E_NOAGGREGATION 80040110)\n", hr);
    Outer outer;
    hr = cf->CreateInstance(&outer, IID_IUnknown, (void **)&outer.inner);
    if (FAILED(hr)) { printf("CreateInstance(aggregated) %08lx\n", hr); return 1; }
    IAudioProcessingObject *apo = NULL;
    hr = outer.QueryInterface(IID_IAudioProcessingObject_, (void **)&apo);
    if (FAILED(hr)) { printf("QI via outer %08lx\n", hr); return 1; }
    IUnknown *back = NULL; apo->QueryInterface(IID_IUnknown, (void **)&back);
    fprintf(stderr, "QI(IUnknown) through APO returns outer: %d\n", back == &outer); back->Release();
    IAudioProcessingObjectRT *rt = NULL; IAudioProcessingObjectConfiguration *cfg = NULL;
    IAudioSystemEffects2 *fx2 = NULL;
    apo->QueryInterface(IID_IAudioProcessingObjectRT_, (void **)&rt);
    apo->QueryInterface(IID_IAudioProcessingObjectConfiguration_, (void **)&cfg);
    apo->QueryInterface(IID_IAudioSystemEffects2_, (void **)&fx2);
    if (!rt || !cfg || !fx2) { printf("QI failed\n"); return 1; }

    APO_REG_PROPERTIES_ *rp = NULL;
    apo->GetRegistrationProperties(&rp);
    fprintf(stderr, "reg: %ls flags=%u ifaces=%u\n", rp->szFriendlyName, rp->Flags, rp->u32NumAPOInterfaces);
    CoTaskMemFree(rp);
    apo->Initialize(0, NULL);

    MediaType mt(FS, CH), mt44(44100, CH);
    IAudioMediaType *sup = NULL;
    hr = apo->IsInputFormatSupported(&mt, &mt, &sup);
    fprintf(stderr, "format float48k: %08lx same=%d\n", hr, sup == &mt);
    hr = apo->IsOutputFormatSupported(&mt, &mt44, &sup);
    fprintf(stderr, "format mismatch: %08lx suggests48k=%d\n", hr, sup == &mt);

    float *buf = (float *)malloc(N * CH * sizeof(float));
    APO_CONNECTION_DESCRIPTOR_ din = {APO_BUF_EXTERNAL, (UINT_PTR)buf, N, &mt, 0}, dout = din;
    APO_CONNECTION_DESCRIPTOR_ *pin = &din, *pout = &dout;
    hr = cfg->LockForProcess(1, &pin, 1, &pout);
    if (FAILED(hr)) { printf("Lock %08lx\n", hr); return 1; }
    APO_CONNECTION_PROPERTY prop = {(UINT_PTR)buf, N, BUFFER_VALID, 0};
    APO_CONNECTION_PROPERTY *pp = &prop;
    auto process = [&]() { prop.u32ValidFrameCount = N; prop.u32BufferFlags = BUFFER_VALID; rt->APOProcess(1, &pp, 1, &pp); };
    auto settle = [&]() {   // let the watcher thread load the config, keep calling APOProcess
        for (int i = 0; i < 30; i++) { memset(buf, 0, N * CH * 4); process(); Sleep(10); }
    };

    const char *mode = argv[4];
    if (!strcmp(mode, "sweep")) {
        settle();
        for (int a = 5; a < argc; a++) {
            double f = atof(argv[a]), ph = 0, dph = 2 * M_PI * f / FS;
            double sumIn = 0, sumOut = 0, sumOutR = 0;
            int total = FS * 2 / N, measure = total / 2;   // 2 s, measure last 1 s
            for (int b = 0; b < total; b++) {
                double in2 = 0;
                for (int i = 0; i < N; i++) {
                    float s = (float)(0.25 * sin(ph)); ph += dph;
                    buf[i * 2] = s; buf[i * 2 + 1] = s; in2 += (double)s * s;
                }
                process();
                if (b >= total - measure) {
                    sumIn += in2;
                    for (int i = 0; i < N; i++) { sumOut += (double)buf[i * 2] * buf[i * 2]; sumOutR += (double)buf[i * 2 + 1] * buf[i * 2 + 1]; }
                }
            }
            printf("%g %.3f %.3f\n", f, 10 * log10(sumOut / sumIn), 10 * log10(sumOutR / sumIn));
        }
    } else if (!strcmp(mode, "impulse")) {
        // unit impulse at sample 0 on both channels, then zeros: prints "outL outR" for argv[5] samples
        settle();
        int total = argc > 5 ? atoi(argv[5]) : 4096, done = 0;
        bool first = true;
        while (done < total) {
            memset(buf, 0, N * CH * 4);
            if (first) { buf[0] = buf[1] = 1.0f; first = false; }
            process();
            for (int i = 0; i < N && done < total; i++, done++) printf("%.9g %.9g\n", buf[i * 2], buf[i * 2 + 1]);
        }
    } else if (!strcmp(mode, "latency")) {
        // what GetLatency reports once the config is loaded: "<100-ns units> <ms>"
        settle();
        HNSTIME t = -1;
        apo->GetLatency(&t);
        printf("%lld %.3f\n", (long long)t, t / 1e4);
    } else if (!strcmp(mode, "bench")) {
        settle();
        unsigned seed = 1;
        LARGE_INTEGER t0, t1, fq; QueryPerformanceFrequency(&fq);
        int blocks = FS * 60 / N;   // 60 s of audio
        double busy = 0;
        for (int b = 0; b < blocks; b++) {
            for (int i = 0; i < N * CH; i++) { seed = seed * 1664525 + 1013904223; buf[i] = ((seed >> 9) / 8388608.0f - 1) * 0.3f; }
            QueryPerformanceCounter(&t0); process(); QueryPerformanceCounter(&t1);
            busy += (double)(t1.QuadPart - t0.QuadPart) / fq.QuadPart;
        }
        printf("60 s of stereo audio processed in %.2f ms -> %.4f %% of one core, %.2f us per 10 ms buffer\n",
               busy * 1000, busy / 60 * 100, busy / blocks * 1e6);
    } else if (!strcmp(mode, "start")) {
        // A stream starting (play after pause = unlock + lock): the very first buffers after each lock,
        // with no settle time, must already have the EQ. Prints the gain of buffers 1, 2 and 20.
        for (int cycle = 0; cycle < 3; cycle++) {
            if (cycle) {
                cfg->UnlockForProcess();
                hr = cfg->LockForProcess(1, &pin, 1, &pout);
                if (FAILED(hr)) { printf("relock %08lx\n", hr); return 1; }
            }
            double ph = 0, dph = 2 * M_PI * 1000 / FS, g[20];
            for (int b = 0; b < 20; b++) {
                double in2 = 0, out2 = 0;
                for (int i = 0; i < N; i++) {
                    float v = (float)(0.5 * sin(ph)); ph += dph;
                    buf[i * 2] = buf[i * 2 + 1] = v; in2 += (double)v * v;
                }
                process();
                for (int i = 0; i < N; i++) out2 += (double)buf[i * 2] * buf[i * 2];
                g[b] = 10 * log10(out2 / in2);
            }
            printf("start %d: buffer1 %.3f dB  buffer2 %.3f dB  buffer20 %.3f dB\n", cycle + 1, g[0], g[1], g[19]);
        }
    } else if (!strcmp(mode, "clip")) {
        // 1 s of a 0.75 sine at 1 kHz in real time (so the watcher writes stats.txt), then 1.2 s quiet
        double ph = 0, dph = 2 * M_PI * 1000 / FS;
        for (int b = 0; b < 100; b++) {
            for (int i = 0; i < N; i++) { float v = (float)(0.75 * sin(ph)); ph += dph; buf[i * 2] = buf[i * 2 + 1] = v; }
            process();
            Sleep(10);
        }
        Sleep(1200);
        printf("clip run done\n");
    } else if (!strcmp(mode, "switch")) {
        // switch [fileA fileB]: alternate two configs (default: two built-in ones) every 100 ms
        static char fa[65536], fb[65536];
        const char *A = "preamp 0\n", *B = "preamp -6\nhp 200 48\npeak 100 6 1\n";
        if (argc > 6) {
            FILE *f = fopen(argv[5], "rb"); size_t n = f ? fread(fa, 1, sizeof fa - 1, f) : 0; if (f) fclose(f); fa[n] = 0;
            f = fopen(argv[6], "rb"); n = f ? fread(fb, 1, sizeof fb - 1, f) : 0; if (f) fclose(f); fb[n] = 0;
            A = fa; B = fb;
        }
        writeFile(argv[2], A); settle();
        double ph = 0, dph = 2 * M_PI * 100 / FS, maxStep = 0, prev = 0; int atB = -1, atI = -1;
        int switches = 0; bool nan = false;
        for (int b = 0; b < 500; b++) {   // 5 s, switch every 100 ms
            if (b % 10 == 0) { writeFile(argv[2], (b / 10) % 2 ? B : A); switches++; }
            for (int i = 0; i < N; i++) { float s = (float)(0.5 * sin(ph)); ph += dph; buf[i * 2] = buf[i * 2 + 1] = s; }
            process();
            for (int i = 0; i < N; i++) {
                double v = buf[i * 2];
                if (!isfinite(v)) nan = true;
                if (b > 0 || i > 0) { double d = fabs(v - prev); if (d > maxStep) { maxStep = d; atB = b; atI = i; } }
                prev = v;
            }
            Sleep(10);
        }
        // a clean 100 Hz sine at amplitude <= 1.0 never steps more than 2*pi*100/48000 = 0.013 per sample
        printf("switches=%d  max sample step=%.4f (clean sine limit 0.013 at gain<=1) at block %d sample %d  nan=%d\n",
               switches, maxStep, atB, atI, nan);
    }
    cfg->UnlockForProcess();
    fx2->Release(); cfg->Release(); rt->Release();
    apo->Release();
    fprintf(stderr, "outer ref back to %ld (expect 1)\n", outer.ref);
    ULONG left = outer.inner->Release();
    typedef HRESULT(__stdcall * CanU)();
    HRESULT can = ((CanU)GetProcAddress(dll, "DllCanUnloadNow"))();
    fprintf(stderr, "final release ref=%lu, DllCanUnloadNow=%s\n", left, can == S_OK ? "yes" : "no");
    return 0;
}
