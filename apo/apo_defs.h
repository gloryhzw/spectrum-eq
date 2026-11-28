// Minimal Windows audio APO declarations (from the Windows SDK audioenginebaseapo.h /
// audiomediatype.h, which the mingw headers do not ship). Vtable order matters.
#pragma once
#include <windows.h>
#include <mmreg.h>
#include <audioapotypes.h>

static const GUID IID_IAudioProcessingObject_ =
    {0xFD7F2B29, 0x24D0, 0x4b5c, {0xB1, 0x77, 0x59, 0x2C, 0x39, 0xF9, 0xCA, 0x10}};
static const GUID IID_IAudioProcessingObjectRT_ =
    {0x9E1D6A6D, 0xDDBC, 0x4E95, {0xA4, 0xC7, 0xAD, 0x64, 0xBA, 0x37, 0x84, 0x6C}};
static const GUID IID_IAudioProcessingObjectConfiguration_ =
    {0x0E5ED805, 0xABA6, 0x49c3, {0x8F, 0x9A, 0x2B, 0x8C, 0x88, 0x9C, 0x4F, 0xA8}};
static const GUID IID_IAudioSystemEffects_ =
    {0x5FA00F27, 0xADD6, 0x499a, {0x8A, 0x9D, 0x6B, 0x98, 0x52, 0x1F, 0xA7, 0x5B}};
static const GUID IID_IAudioSystemEffects2_ =
    {0xBAFE99D2, 0x7436, 0x44CE, {0x9E, 0x0E, 0x4D, 0x89, 0xAF, 0xBF, 0xFF, 0x56}};
static const GUID IID_IAudioMediaType_ =
    {0x4E997F73, 0xB71F, 0x4798, {0x87, 0x3B, 0xED, 0x7D, 0xFC, 0xF1, 0x5B, 0x4D}};
static const GUID SUBTYPE_IEEE_FLOAT_ =
    {0x00000003, 0x0000, 0x0010, {0x80, 0x00, 0x00, 0xaa, 0x00, 0x38, 0x9b, 0x71}};

#define APOERR_ALREADY_INITIALIZED   ((HRESULT)0x887D0001)
#define APOERR_NOT_INITIALIZED       ((HRESULT)0x887D0002)
#define APOERR_FORMAT_NOT_SUPPORTED  ((HRESULT)0x887D0003)
#define APOERR_APO_LOCKED            ((HRESULT)0x887D000A)
#define APOERR_ALREADY_UNLOCKED      ((HRESULT)0x887D0006)

typedef struct {
    GUID guidFormatType;
    DWORD dwSamplesPerFrame;
    DWORD dwBytesPerSampleContainer;
    DWORD dwValidBitsPerSample;
    FLOAT fFramesPerSecond;
    DWORD dwChannelMask;
} UNCOMPRESSEDAUDIOFORMAT_;

struct IAudioMediaType : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE IsCompressedFormat(BOOL *pfCompressed) = 0;
    virtual HRESULT STDMETHODCALLTYPE IsEqual(IAudioMediaType *pIAudioType, DWORD *pdwFlags) = 0;
    virtual const WAVEFORMATEX *STDMETHODCALLTYPE GetAudioFormat() = 0;
    virtual HRESULT STDMETHODCALLTYPE GetUncompressedAudioFormat(UNCOMPRESSEDAUDIOFORMAT_ *p) = 0;
};

enum APO_CONNECTION_BUFFER_TYPE_ { APO_BUF_ALLOCATED = 0, APO_BUF_EXTERNAL = 1, APO_BUF_DEPENDANT = 2 };

typedef struct {
    APO_CONNECTION_BUFFER_TYPE_ Type;
    UINT_PTR pBuffer;
    UINT32 u32MaxFrameCount;
    IAudioMediaType *pFormat;
    UINT32 u32Signature;
} APO_CONNECTION_DESCRIPTOR_;

enum { APO_FLAG_INPLACE_ = 0x1, APO_FLAG_DEFAULT_ = 0xE };

typedef struct {
    CLSID clsid;
    UINT32 Flags;   // APO_FLAG enum (4 bytes)
    WCHAR szFriendlyName[256];
    WCHAR szCopyrightInfo[256];
    UINT32 u32MajorVersion;
    UINT32 u32MinorVersion;
    UINT32 u32MinInputConnections;
    UINT32 u32MaxInputConnections;
    UINT32 u32MinOutputConnections;
    UINT32 u32MaxOutputConnections;
    UINT32 u32MaxInstances;
    UINT32 u32NumAPOInterfaces;
    IID iidAPOInterfaceList[1];
} APO_REG_PROPERTIES_;

struct IAudioProcessingObjectRT : public IUnknown {
    virtual void STDMETHODCALLTYPE APOProcess(UINT32 nIn, APO_CONNECTION_PROPERTY **ppIn,
                                              UINT32 nOut, APO_CONNECTION_PROPERTY **ppOut) = 0;
    virtual UINT32 STDMETHODCALLTYPE CalcInputFrames(UINT32 outFrames) = 0;
    virtual UINT32 STDMETHODCALLTYPE CalcOutputFrames(UINT32 inFrames) = 0;
};

struct IAudioProcessingObjectConfiguration : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE LockForProcess(UINT32 nIn, APO_CONNECTION_DESCRIPTOR_ **ppIn,
                                                     UINT32 nOut, APO_CONNECTION_DESCRIPTOR_ **ppOut) = 0;
    virtual HRESULT STDMETHODCALLTYPE UnlockForProcess() = 0;
};

struct IAudioProcessingObject : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE Reset() = 0;
    virtual HRESULT STDMETHODCALLTYPE GetLatency(HNSTIME *pTime) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetRegistrationProperties(APO_REG_PROPERTIES_ **pp) = 0;
    virtual HRESULT STDMETHODCALLTYPE Initialize(UINT32 cbDataSize, BYTE *pbyData) = 0;
    virtual HRESULT STDMETHODCALLTYPE IsInputFormatSupported(IAudioMediaType *pOpposite,
                                                             IAudioMediaType *pRequested,
                                                             IAudioMediaType **ppSupported) = 0;
    virtual HRESULT STDMETHODCALLTYPE IsOutputFormatSupported(IAudioMediaType *pOpposite,
                                                              IAudioMediaType *pRequested,
                                                              IAudioMediaType **ppSupported) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetInputChannelCount(UINT32 *pCount) = 0;
};

struct IAudioSystemEffects : public IUnknown {};

struct IAudioSystemEffects2 : public IAudioSystemEffects {
    virtual HRESULT STDMETHODCALLTYPE GetEffectsList(GUID **ppEffectsIds, UINT *pcEffects, HANDLE Event) = 0;
};
