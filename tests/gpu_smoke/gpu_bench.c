// gpu_bench.c — time gpu_bench.spv on the GPU vs the CPU (1 core and all cores).
#include <vulkan/vulkan.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <time.h>
#include <unistd.h>

#define CHECK(x) do { VkResult r_ = (x); if (r_ != VK_SUCCESS) { \
    fprintf(stderr, "FAIL: %s -> VkResult %d (line %d)\n", #x, r_, __LINE__); exit(1); } } while (0)
#define GX 4096u

static double now_ms(void) {
    struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1e3 + t.tv_nsec / 1e6;
}
static void cpu_range(const uint32_t *in, uint32_t *out, size_t a, size_t b, uint32_t rounds) {
    for (size_t i = a; i < b; i++) {
        uint32_t v = in[i], acc = 0;
        for (uint32_t r = 0; r < rounds; r++) {
            acc += (uint32_t)__builtin_popcount(v ^ 0xA5A5A5A5u) * 1000u + (v & 0xFFu);
            v = v * 1664525u + 1013904223u;
        }
        out[i] = acc;
    }
}
typedef struct { const uint32_t *in; uint32_t *out; size_t a, b; uint32_t rounds; } Job;
static void *cpu_thread(void *p) { Job *j = p; cpu_range(j->in, j->out, j->a, j->b, j->rounds); return NULL; }
static void cpu_mt(const uint32_t *in, uint32_t *out, size_t n, uint32_t rounds, int nt) {
    pthread_t th[64]; Job jobs[64];
    for (int t = 0; t < nt; t++) {
        jobs[t] = (Job){ in, out, n * t / nt, n * (t + 1) / nt, rounds };
        pthread_create(&th[t], NULL, cpu_thread, &jobs[t]);
    }
    for (int t = 0; t < nt; t++) pthread_join(th[t], NULL);
}
static uint32_t *load_spv(const char *path, size_t *size) {
    FILE *f = fopen(path, "rb");
    if (!f) { fprintf(stderr, "FAIL: cannot open %s\n", path); exit(1); }
    fseek(f, 0, SEEK_END); *size = (size_t)ftell(f); fseek(f, 0, SEEK_SET);
    uint32_t *buf = malloc(*size);
    if (fread(buf, 1, *size, f) != *size) { fprintf(stderr, "FAIL: read %s\n", path); exit(1); }
    fclose(f); return buf;
}
static uint32_t find_mem(VkPhysicalDevice pd, uint32_t bits, VkMemoryPropertyFlags want) {
    VkPhysicalDeviceMemoryProperties mp; vkGetPhysicalDeviceMemoryProperties(pd, &mp);
    for (uint32_t i = 0; i < mp.memoryTypeCount; i++)
        if ((bits & (1u << i)) && (mp.memoryTypes[i].propertyFlags & want) == want) return i;
    fprintf(stderr, "FAIL: no host-visible coherent memory type\n"); exit(1);
}
static void make_buf(VkDevice d, VkPhysicalDevice pd, VkDeviceSize sz, VkBuffer *b, VkDeviceMemory *m) {
    VkBufferCreateInfo bi = { .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = sz,
        .usage = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, .sharingMode = VK_SHARING_MODE_EXCLUSIVE };
    CHECK(vkCreateBuffer(d, &bi, NULL, b));
    VkMemoryRequirements req; vkGetBufferMemoryRequirements(d, *b, &req);
    VkMemoryAllocateInfo ai = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .allocationSize = req.size,
        .memoryTypeIndex = find_mem(pd, req.memoryTypeBits,
            VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT) };
    CHECK(vkAllocateMemory(d, &ai, NULL, m));
    CHECK(vkBindBufferMemory(d, *b, *m, 0));
}

int main(int argc, char **argv) {
    const char *spv_path = argc > 1 ? argv[1] : "gpu_bench.spv";
    size_t n = 16u * 1024u * 1024u;
    const uint32_t rounds_list[] = { 1, 16, 128 };
    int nt = (int)sysconf(_SC_NPROCESSORS_ONLN); if (nt < 1) nt = 1; if (nt > 64) nt = 64;

    VkApplicationInfo app = { .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .apiVersion = VK_API_VERSION_1_1 };
    VkInstanceCreateInfo ici = { .sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app };
    VkInstance inst; CHECK(vkCreateInstance(&ici, NULL, &inst));
    uint32_t npd = 0; CHECK(vkEnumeratePhysicalDevices(inst, &npd, NULL));
    if (!npd) { fprintf(stderr, "FAIL: no Vulkan devices\n"); return 1; }
    VkPhysicalDevice pds[8]; if (npd > 8) npd = 8;
    CHECK(vkEnumeratePhysicalDevices(inst, &npd, pds));
    VkPhysicalDevice pd = pds[0]; VkPhysicalDeviceProperties props;
    for (uint32_t i = 0; i < npd; i++) {
        vkGetPhysicalDeviceProperties(pds[i], &props);
        if (props.deviceType == VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU ||
            props.deviceType == VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU) { pd = pds[i]; break; }
    }
    vkGetPhysicalDeviceProperties(pd, &props);
    int is_gpu = props.deviceType == VK_PHYSICAL_DEVICE_TYPE_INTEGRATED_GPU ||
                 props.deviceType == VK_PHYSICAL_DEVICE_TYPE_DISCRETE_GPU;
    if ((VkDeviceSize)n * 4 > props.limits.maxStorageBufferRange) n = props.limits.maxStorageBufferRange / 4;
    printf("GPU    : %s (%s)\n", props.deviceName, is_gpu ? "real GPU" : "NOT a GPU - CPU/software");
    printf("CPU    : %d cores\n", nt);
    printf("Items  : %zu (%zu MB per buffer)\n\n", n, n * 4 / (1024 * 1024));

    uint32_t nq = 0; vkGetPhysicalDeviceQueueFamilyProperties(pd, &nq, NULL);
    VkQueueFamilyProperties qf[16]; if (nq > 16) nq = 16;
    vkGetPhysicalDeviceQueueFamilyProperties(pd, &nq, qf);
    uint32_t qfi = UINT32_MAX;
    for (uint32_t i = 0; i < nq; i++) if (qf[i].queueFlags & VK_QUEUE_COMPUTE_BIT) { qfi = i; break; }
    if (qfi == UINT32_MAX) { fprintf(stderr, "FAIL: no compute queue\n"); return 1; }
    float prio = 1.0f;
    VkDeviceQueueCreateInfo qci = { .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
        .queueFamilyIndex = qfi, .queueCount = 1, .pQueuePriorities = &prio };
    VkDeviceCreateInfo dci = { .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
        .queueCreateInfoCount = 1, .pQueueCreateInfos = &qci };
    VkDevice dev; CHECK(vkCreateDevice(pd, &dci, NULL, &dev));
    VkQueue q; vkGetDeviceQueue(dev, qfi, 0, &q);

    VkDeviceSize sz = (VkDeviceSize)n * 4;
    VkBuffer bin, bout; VkDeviceMemory min, mout;
    make_buf(dev, pd, sz, &bin, &min); make_buf(dev, pd, sz, &bout, &mout);
    uint32_t *in, *gout;
    CHECK(vkMapMemory(dev, min, 0, sz, 0, (void **)&in));
    CHECK(vkMapMemory(dev, mout, 0, sz, 0, (void **)&gout));
    for (size_t i = 0; i < n; i++) in[i] = (uint32_t)i * 2654435761u;
    uint32_t *cin = malloc(sz), *cout = malloc(sz);
    memcpy(cin, in, sz);

    size_t spv_sz; uint32_t *spv = load_spv(spv_path, &spv_sz);
    VkShaderModuleCreateInfo smci = { .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO,
        .codeSize = spv_sz, .pCode = spv };
    VkShaderModule sm; CHECK(vkCreateShaderModule(dev, &smci, NULL, &sm));
    VkDescriptorSetLayoutBinding binds[2] = {
        { 0, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1, VK_SHADER_STAGE_COMPUTE_BIT, NULL },
        { 1, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1, VK_SHADER_STAGE_COMPUTE_BIT, NULL } };
    VkDescriptorSetLayoutCreateInfo dslci = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
        .bindingCount = 2, .pBindings = binds };
    VkDescriptorSetLayout dsl; CHECK(vkCreateDescriptorSetLayout(dev, &dslci, NULL, &dsl));
    VkPushConstantRange pcr = { VK_SHADER_STAGE_COMPUTE_BIT, 0, 4 };
    VkPipelineLayoutCreateInfo plci = { .sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO,
        .setLayoutCount = 1, .pSetLayouts = &dsl, .pushConstantRangeCount = 1, .pPushConstantRanges = &pcr };
    VkPipelineLayout pl; CHECK(vkCreatePipelineLayout(dev, &plci, NULL, &pl));
    VkComputePipelineCreateInfo cpci = { .sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
        .stage = { .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
                   .stage = VK_SHADER_STAGE_COMPUTE_BIT, .module = sm, .pName = "main" }, .layout = pl };
    VkPipeline pipe; CHECK(vkCreateComputePipelines(dev, VK_NULL_HANDLE, 1, &cpci, NULL, &pipe));
    VkDescriptorPoolSize ps = { VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 2 };
    VkDescriptorPoolCreateInfo dpci = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
        .maxSets = 1, .poolSizeCount = 1, .pPoolSizes = &ps };
    VkDescriptorPool dp; CHECK(vkCreateDescriptorPool(dev, &dpci, NULL, &dp));
    VkDescriptorSetAllocateInfo dsai = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
        .descriptorPool = dp, .descriptorSetCount = 1, .pSetLayouts = &dsl };
    VkDescriptorSet ds; CHECK(vkAllocateDescriptorSets(dev, &dsai, &ds));
    VkDescriptorBufferInfo dbi[2] = { { bin, 0, VK_WHOLE_SIZE }, { bout, 0, VK_WHOLE_SIZE } };
    VkWriteDescriptorSet w[2];
    for (int i = 0; i < 2; i++) w[i] = (VkWriteDescriptorSet){ .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET,
        .dstSet = ds, .dstBinding = (uint32_t)i, .descriptorCount = 1,
        .descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, .pBufferInfo = &dbi[i] };
    vkUpdateDescriptorSets(dev, 2, w, 0, NULL);
    VkCommandPoolCreateInfo cpi = { .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
        .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT, .queueFamilyIndex = qfi };
    VkCommandPool cp; CHECK(vkCreateCommandPool(dev, &cpi, NULL, &cp));
    VkCommandBufferAllocateInfo cbai = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
        .commandPool = cp, .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1 };
    VkCommandBuffer cb; CHECK(vkAllocateCommandBuffers(dev, &cbai, &cb));
    VkFenceCreateInfo fci = { .sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO };
    VkFence fence; CHECK(vkCreateFence(dev, &fci, NULL, &fence));
    uint32_t gy = (uint32_t)((n + GX * 64 - 1) / (GX * 64));

    printf("%-8s %12s %12s %12s %10s %10s  %s\n",
           "rounds", "CPU 1-core", "CPU all", "GPU", "vs 1-core", "vs all", "check");
    int all_ok = 1;
    for (size_t k = 0; k < sizeof rounds_list / sizeof *rounds_list; k++) {
        uint32_t rounds = rounds_list[k];
        CHECK(vkResetCommandBuffer(cb, 0));
        VkCommandBufferBeginInfo cbbi = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO };
        CHECK(vkBeginCommandBuffer(cb, &cbbi));
        vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pipe);
        vkCmdBindDescriptorSets(cb, VK_PIPELINE_BIND_POINT_COMPUTE, pl, 0, 1, &ds, 0, NULL);
        vkCmdPushConstants(cb, pl, VK_SHADER_STAGE_COMPUTE_BIT, 0, 4, &rounds);
        vkCmdDispatch(cb, GX, gy, 1);
        VkMemoryBarrier mb = { .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
            .srcAccessMask = VK_ACCESS_SHADER_WRITE_BIT, .dstAccessMask = VK_ACCESS_HOST_READ_BIT };
        vkCmdPipelineBarrier(cb, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_HOST_BIT,
            0, 1, &mb, 0, NULL, 0, NULL);
        CHECK(vkEndCommandBuffer(cb));
        VkSubmitInfo si = { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &cb };

        double gpu = 1e18;
        for (int rep = 0; rep < 6; rep++) {
            CHECK(vkResetFences(dev, 1, &fence));
            double t0 = now_ms();
            CHECK(vkQueueSubmit(q, 1, &si, fence));
            CHECK(vkWaitForFences(dev, 1, &fence, VK_TRUE, 30000000000ull));
            double dt = now_ms() - t0;
            if (rep > 0 && dt < gpu) gpu = dt;
        }
        double t0 = now_ms(); cpu_range(cin, cout, 0, n, rounds); double cpu1 = now_ms() - t0;
        double cpun = 1e18;
        for (int rep = 0; rep < 3; rep++) {
            t0 = now_ms(); cpu_mt(cin, cout, n, rounds, nt);
            double dt = now_ms() - t0; if (dt < cpun) cpun = dt;
        }
        size_t bad = 0;
        for (size_t i = 0; i < n; i++) if (gout[i] != cout[i]) bad++;
        if (bad) all_ok = 0;
        printf("%-8u %10.1fms %10.1fms %10.1fms %9.1fx %9.1fx  %s\n",
               rounds, cpu1, cpun, gpu, cpu1 / gpu, cpun / gpu, bad ? "MISMATCH" : "ok");
    }
    printf("\nResult : %s\n", all_ok ? "all GPU outputs match CPU" : "FAIL - GPU output mismatch");
    printf("(\"vs\" = how many times faster the GPU is; below 1.0x means the CPU won)\n");

    vkDestroyFence(dev, fence, NULL); vkDestroyCommandPool(dev, cp, NULL);
    vkDestroyDescriptorPool(dev, dp, NULL); vkDestroyPipeline(dev, pipe, NULL);
    vkDestroyPipelineLayout(dev, pl, NULL); vkDestroyDescriptorSetLayout(dev, dsl, NULL);
    vkDestroyShaderModule(dev, sm, NULL);
    vkUnmapMemory(dev, min); vkUnmapMemory(dev, mout);
    vkDestroyBuffer(dev, bin, NULL); vkDestroyBuffer(dev, bout, NULL);
    vkFreeMemory(dev, min, NULL); vkFreeMemory(dev, mout, NULL);
    vkDestroyDevice(dev, NULL); vkDestroyInstance(inst, NULL);
    free(spv); free(cin); free(cout);
    return all_ok ? 0 : 1;
}
