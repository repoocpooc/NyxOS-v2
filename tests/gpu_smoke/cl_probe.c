#define CL_TARGET_OPENCL_VERSION 300
#include <CL/cl.h>
#include <dlfcn.h>
#include <stdio.h>

typedef cl_int (*GetPlatformIDs)(cl_uint, cl_platform_id *, cl_uint *);
typedef cl_int (*GetPlatformInfo)(cl_platform_id, cl_platform_info, size_t, void *, size_t *);
typedef cl_int (*GetDeviceIDs)(cl_platform_id, cl_device_type, cl_uint, cl_device_id *, cl_uint *);
typedef cl_int (*GetDeviceInfo)(cl_device_id, cl_device_info, size_t, void *, size_t *);

int main(int argc, char **argv) {
    const char *lib = argc > 1 ? argv[1] : "/vendor/lib64/libOpenCL.so";
    void *h = dlopen(lib, RTLD_NOW | RTLD_LOCAL);
    if (!h) { printf("FAIL: cannot load %s\n  %s\n", lib, dlerror()); return 1; }
    printf("Loaded : %s\n", lib);
    GetPlatformIDs  pIDs  = (GetPlatformIDs)dlsym(h, "clGetPlatformIDs");
    GetPlatformInfo pInfo = (GetPlatformInfo)dlsym(h, "clGetPlatformInfo");
    GetDeviceIDs    dIDs  = (GetDeviceIDs)dlsym(h, "clGetDeviceIDs");
    GetDeviceInfo   dInfo = (GetDeviceInfo)dlsym(h, "clGetDeviceInfo");
    if (!pIDs || !pInfo || !dIDs || !dInfo) { printf("FAIL: missing OpenCL functions\n"); return 1; }

    cl_uint np = 0; cl_platform_id ps[8];
    cl_int e = pIDs(8, ps, &np);
    if (e != CL_SUCCESS || np == 0) { printf("FAIL: no platforms (err %d)\n", e); return 1; }
    for (cl_uint i = 0; i < np; i++) {
        char s[256] = {0}, v[256] = {0};
        pInfo(ps[i], CL_PLATFORM_NAME, sizeof s, s, NULL);
        pInfo(ps[i], CL_PLATFORM_VERSION, sizeof v, v, NULL);
        printf("Platform #%u: %s (%s)\n", i, s, v);
        cl_uint nd = 0; cl_device_id ds[8];
        if (dIDs(ps[i], CL_DEVICE_TYPE_ALL, 8, ds, &nd) != CL_SUCCESS) continue;
        for (cl_uint j = 0; j < nd; j++) {
            char dn[256] = {0}, dv[256] = {0}; cl_uint cu = 0; cl_ulong mem = 0;
            dInfo(ds[j], CL_DEVICE_NAME, sizeof dn, dn, NULL);
            dInfo(ds[j], CL_DEVICE_VERSION, sizeof dv, dv, NULL);
            dInfo(ds[j], CL_DEVICE_MAX_COMPUTE_UNITS, sizeof cu, &cu, NULL);
            dInfo(ds[j], CL_DEVICE_GLOBAL_MEM_SIZE, sizeof mem, &mem, NULL);
            printf("  Device #%u: %s | %s | %u compute units | %llu MB\n",
                   j, dn, dv, cu, (unsigned long long)(mem >> 20));
        }
    }
    printf("Result : PASS - OpenCL GPU reachable\n");
    return 0;
}
