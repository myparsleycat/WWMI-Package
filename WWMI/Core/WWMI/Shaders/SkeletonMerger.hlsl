
cbuffer Skeleton : register(b8)
{
  float4 Skeleton[768];
}

RWBuffer<float4> MergedSkeleton : register(u6);

Texture1D<float4> IniParams : register(t120);

#define CustomMeshScale IniParams[1].x
#define VertexGroupOffset IniParams[1].z
#define VertexGroupCount IniParams[1].w


#ifdef COMPUTE_SHADER

[numthreads(64,1,1)]
void main(uint3 ThreadId : SV_DispatchThreadID)
{
    int vg_id = ThreadId.x;
    if (vg_id >= VertexGroupCount) {
        return;
    }

    int source = vg_id * 3;
    float4 row0 = Skeleton[source];
    float4 row1 = Skeleton[source + 1];
    float4 row2 = Skeleton[source + 2];
    if (any(row0 != 0) || any(row1 != 0) || any(row2 != 0)) {
        int target = int(VertexGroupOffset) * 3 + source;
        MergedSkeleton[target] = row0 * CustomMeshScale;
        MergedSkeleton[target + 1] = row1 * CustomMeshScale;
        MergedSkeleton[target + 2] = row2 * CustomMeshScale;
    }
}

#endif