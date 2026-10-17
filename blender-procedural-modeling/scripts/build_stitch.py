"""
格点图案 · 绣片程序化建模（十字绣 / 挑花 / 像素画 / 马赛克）

从 calibrate_lattice.py 反演出的 N×M 针脚网格 → 布面 + 真实交叉针脚几何

坐标：Z 向上，绣片在 XY 平面，单位米

命令行（参数必须放在 `--` 之后，Blender 才不吞掉）
------------------------------------------------
  Blender --background --python build_stitch.py -- [选项]
    --grid  grid.txt   从文件读网格（. 空 / W / P / R），覆盖脚本里的 GRID_SRC
    --out   DIR        输出目录，默认当前工作目录
    --name  NAME       产物文件名前缀，默认 stitch
    --quick            640px / 24spp 低质量先验构图（约 8 秒）
    --inset N          针脚端点在格内的内缩比例，默认 0.008（孔对孔）
    --suffix S         渲染图文件名后缀
"""
import bpy
import bmesh
import math
import json
import os
import sys
from mathutils import Vector, Matrix

# ============================================================
# 0. 参数
# ============================================================

CELL = 0.0020          # 针距 2mm（挑花实物约 1–1.5mm，这里放大便于观察）
THREAD_R = 0.00040     # 绣线半径 0.40mm（约 3 股棉线）
# 拱高：真实挑花的两道线两端都扎进布里，中段抬起；
# 上面那道必须跨过下面那道，所以拱高不同，交叉处才是真的「压住」而不是互相穿插。
ARCH_UNDER = 0.75      # 下面那道线的拱高（× 半径）
ARCH_OVER = 2.10       # 上面那道线的拱高（× 半径）
# 端点位置：从参考图量得「单针臂半跨 = 0.54 × 针距」，
# 也就是臂端要越过格角 0.04 格 —— 相邻针脚在格角处交叠，绣面才连成一片。
# 内缩 0.055 会让每枚针脚困在自己格里，视觉上就是「散落的 X」而不是挑花。
INSET = 0.008          # 孔对孔：端点几乎压在网格交点上，相邻针脚在交点处自然咬合
MARGIN_CELLS = 2.2     # 布面四周留白（格）
FABRIC_DARK = (0.026, 0.029, 0.042, 1.0)   # 深靛蓝黑布底（对应参考图黑底）

# 下面这套网格是 worked example（罗泾十字挑花 27×23）。
# 换项目时用 --grid 传文件覆盖，不必改脚本。
GRID_SRC = [
    "...........W...W...........",
    ".......P..WWW.WWW..P.......",
    ".P....PPP..WW.WW..PPP....P.",
    "P.P..P...P...W...P...P..P.P",
    "P...PP.P..P.W.W.P..P.PP...P",
    ".PPP.P..P..W.W.W..P..P.PPP.",
    "..P...PP....W.W....PP...P..",
    ".........WWW.W.WWW.........",
    "........W..RR.RR..W........",
    ".......W..R..P..R..W.......",
    "......WW.RR.PPP.RR.WW......",
    "......WW.RR.PPP.RR.WW......",
    "......WW.RR.PPP.RR.WW......",
    ".......W..R..P..R..W.......",
    "........W..RR.RR..W........",
    ".........WWW.R.WWW.........",
    "..........WWW.WWW..........",
    ".............W.............",
    "............W.W............",
    "...........WW.WW...........",
    "............W.W............",
    "...........WW.WW...........",
    "............W.W............",
]

# 线程基色按「目标渲染色」反推：曝光 -4 档后 K≈1，albedo 几乎等于输出线性值，
# 所以这里直接填参考图的 sRGB 反线性化值，让渲染色与参考图对齐。
THREAD_COLORS = {
    "W": (0.930, 0.930, 0.930),   # 参考 #F7F7F7
    "P": (0.900, 0.400, 0.530),   # 参考 #F4ACC3 浅粉
    "R": (0.600, 0.006, 0.110),   # 参考 #CB0D5F 玫红
}

# NX / NY 必须等到 ARGV 处理完（--grid 可能替换 GRID_SRC）之后再算，
# 否则会拿脚本内置那套网格的尺寸去算布面大小和行号翻转 —— 图案会整个错位：
# 行号翻转用旧 NY 会把下半部分推到负坐标、布面也只按旧列数裁，
# 渲染出来是「半个图案挂在布外面」。见文件末尾「4. 网格尺寸」。

# ============================================================
# 1. 场景清理
# ============================================================

def reset_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system = 'METRIC'
    scene.unit_settings.scale_length = 1.0
    return scene


# ============================================================
# 2. 布面
# ============================================================

def build_cloth():
    """布面：细分平面 + 极轻的褶皱，让表面不是死板的一整块。"""
    w = (NX + MARGIN_CELLS * 2) * CELL
    h = (NY + MARGIN_CELLS * 2) * CELL

    mesh = bpy.data.meshes.new("GEO-ClothMesh")
    bm = bmesh.new()
    bmesh.ops.create_grid(bm, x_segments=110, y_segments=98, size=1.0)
    bm.to_mesh(mesh)
    bm.free()

    obj = bpy.data.objects.new("GEO-Cloth", mesh)
    bpy.context.collection.objects.link(obj)

    # 缩放到实际尺寸并居中
    obj.scale = (w / 2.0, h / 2.0, 1.0)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    obj.select_set(False)

    # 极轻的起伏：真实布料不会绝对平整
    for v in mesh.vertices:
        x, y = v.co.x, v.co.y
        # 用 cos(x) 而非 sin(x)：起伏关于 x=0 为偶函数，左右镜像后完全一致
        v.co.z += (math.cos(x * 42.0) * math.cos(y * 37.0) * 0.000010
                   + math.cos(x * 11.0) * math.cos(y * 9.0) * 0.000016)

    for p in mesh.polygons:
        p.use_smooth = True

    # 实体化：绣片有厚度
    solid = obj.modifiers.new("Solidify", 'SOLIDIFY')
    solid.thickness = 0.0009
    solid.offset = -1.0

    bpy.ops.object.shade_smooth()
    return obj


def cloth_material():
    """布底：深靛蓝黑 + 经纬织纹凹凸。"""
    mat = bpy.data.materials.new("MAT-Cloth")
    mat.use_nodes = True
    nt = mat.node_tree
    nodes, links = nt.nodes, nt.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputMaterial"); out.location = (900, 0)
    bsdf = nodes.new("ShaderNodeBsdfPrincipled"); bsdf.location = (600, 0)
    bsdf.inputs["Base Color"].default_value = FABRIC_DARK
    bsdf.inputs["Roughness"].default_value = 0.94
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.22
    links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    # 经线 / 纬线：两组高频 Wave，交叉后做凹凸
    coord = nodes.new("ShaderNodeTexCoord"); coord.location = (-900, 0)

    def stripe(angle_deg, y_off):
        w = nodes.new("ShaderNodeTexWave"); w.location = (-700, y_off)
        w.wave_type = 'BANDS'
        w.bands_direction = 'X'
        w.wave_profile = 'SIN'
        w.inputs["Scale"].default_value = 1.0 / (CELL / 9.0)   # 线宽约 1/9 针距
        w.inputs["Distortion"].default_value = 0.0
        m = nodes.new("ShaderNodeMapping"); m.location = (-820, y_off)
        m.inputs["Rotation"].default_value = (0, 0, math.radians(angle_deg))
        m.inputs["Scale"].default_value = (1, 1, 1)
        links.new(coord.outputs["Object"], m.inputs["Vector"])
        links.new(m.outputs["Vector"], w.inputs["Vector"])
        return w

    warp = stripe(0, 200)
    weft = stripe(90, -200)

    mix = nodes.new("ShaderNodeMixRGB"); mix.location = (-450, 0)
    mix.blend_type = 'MULTIPLY'
    mix.inputs["Fac"].default_value = 1.0
    links.new(warp.outputs["Color"], mix.inputs["Color1"])
    links.new(weft.outputs["Color"], mix.inputs["Color2"])

    bump = nodes.new("ShaderNodeBump"); bump.location = (-200, -150)
    bump.inputs["Strength"].default_value = 0.42
    bump.inputs["Distance"].default_value = 0.00006
    links.new(mix.outputs["Color"], bump.inputs["Height"])
    links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    return mat


# ============================================================
# 3. 十字针脚
# ============================================================

def tube_into(bm, p0, p1, radius, sides=8, segs=9, arch=0.0, color_idx=0,
              strand_phase=0.0):
    """沿 p0→p1 生成一根带拱起的绣线管，直接写进共享 bmesh。"""
    d = p1 - p0
    L = d.length
    if L < 1e-9:
        return
    dirv = d.normalized()

    # 横截面用偶数边（8 边）：镜像后环上顶点角 θ → π−θ 仍落在同一组顶点上，
    # 保证左右镜像的两根绣线在几何上严格重合，而不只是轮廓相同。
    # 垂直于线方向的横截面基向量
    up = Vector((0, 0, 1))
    if abs(dirv.dot(up)) > 0.99:
        up = Vector((0, 1, 0))
    side = dirv.cross(up).normalized()
    nrm = side.cross(dirv).normalized()

    rings = []
    for s in range(segs + 1):
        t = s / segs
        center = p0 + d * t
        # 拱起：两端落在布上，中段抬起
        center = center + Vector((0, 0, arch * math.sin(math.pi * t)))
        # 端点略收细，避免断面过于生硬
        taper = 1.0
        if t < 0.08:
            taper = 0.94 + 0.06 * (t / 0.08)
        elif t > 0.92:
            taper = 0.94 + 0.06 * ((1.0 - t) / 0.08)
        r = radius * taper
        # 线身细微的粗细起伏（真实绣线的不均匀）
        # 用 cos((t-0.5)·k)：关于 t=0.5 为偶函数，反向走线与镜像走线都得到相同轮廓
        r *= 1.0 + 0.055 * math.cos((t - 0.5) * 21.0 + strand_phase)

        ring = []
        for k in range(sides):
            a = 2.0 * math.pi * k / sides
            offset = side * (math.cos(a) * r) + nrm * (math.sin(a) * r)
            ring.append(bm.verts.new(center + offset))
        rings.append(ring)

    bm.verts.ensure_lookup_table()
    made = []
    for s in range(segs):
        r0, r1 = rings[s], rings[s + 1]
        for k in range(sides):
            k2 = (k + 1) % sides
            try:
                f = bm.faces.new((r0[k], r0[k2], r1[k2], r1[k]))
                f.smooth = True
                made.append(f)
            except ValueError:
                pass
    # 端盖
    for ring, flip in ((rings[0], True), (rings[-1], False)):
        try:
            f = bm.faces.new(list(reversed(ring)) if flip else ring)
            f.smooth = True
            made.append(f)
        except ValueError:
            pass
    return made


def build_stitches():
    """
    每个格子一枚十字针脚：两道对角线，第二道抬起一点压在第一道之上。
    端点内缩，使相邻针脚的尖角在格角处几乎相接 —— 与挑花实物一致。
    """
    mesh = bpy.data.meshes.new("GEO-StitchMesh")
    bm = bmesh.new()

    # 材质索引：0=W 1=P 2=R。网格里出现的任何非 '.' 字符都算一枚针脚：
    # 认得的用它的槽位，不认得的（如单色图常用的 'X'）落到 0 号槽。
    idx_of = {"W": 0, "P": 1, "R": 2}
    counts = {"W": 0, "P": 0, "R": 0}

    pattern_w = NX * CELL
    pattern_h = NY * CELL
    ox = -pattern_w / 2.0
    oy = -pattern_h / 2.0
    zi = CELL * INSET

    for j, row in enumerate(GRID_SRC):
        for i, ch in enumerate(row):
            if ch in (".", " "):
                continue
            slot = idx_of.get(ch, 0)
            key = ("W", "P", "R")[slot]
            counts[key] += 1
            # 第 0 行放最上面：Blender +Y 向上，网格 j 向下数
            jj = NY - 1 - j
            x0 = ox + i * CELL + zi
            x1 = ox + (i + 1) * CELL - zi
            y0 = oy + jj * CELL + zi
            y1 = oy + (jj + 1) * CELL - zi
            z = 0.00006  # 绣线坐在布面之上一点

            # 相位只与「到中线的距离」和行号有关 → 左右镜像的针脚得到同样的线身起伏
            phase = (abs(i - (NX - 1) / 2.0) * 7.3 + j * 13.7)
            faces = []
            # 第一道（下层）：左下 → 右上，两端落布、中段微拱
            faces += tube_into(bm, Vector((x0, y0, z)), Vector((x1, y1, z)),
                               THREAD_R, arch=THREAD_R * ARCH_UNDER, strand_phase=phase)
            # 第二道（上层）：左上 → 右下，拱得更高，交叉处正好压在下面那道之上
            faces += tube_into(bm, Vector((x0, y1, z)), Vector((x1, y0, z)),
                               THREAD_R, arch=THREAD_R * ARCH_OVER, strand_phase=phase + 2.1)
            for f in faces:
                f.material_index = slot

    bm.to_mesh(mesh)
    bm.free()

    obj = bpy.data.objects.new("GEO-Stitches", mesh)
    bpy.context.collection.objects.link(obj)
    bpy.ops.object.shade_smooth()
    return obj, counts


def thread_material(name, rgb):
    """绣线：棉丝混纺的手感 —— 中等粗糙 + sheen + 极细的股线凹凸。"""
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    nodes, links = nt.nodes, nt.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputMaterial"); out.location = (900, 0)
    bsdf = nodes.new("ShaderNodeBsdfPrincipled"); bsdf.location = (600, 0)
    bsdf.inputs["Base Color"].default_value = (*rgb, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.52
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.22
    # 绒光只能极轻，而且必须染色：默认的白色 sheen 会在整根线上糊一层白雾，
    # 浅粉会被洗成纯白（之前「粉色针脚渲染不出来」就是这个原因）
    if "Sheen Weight" in bsdf.inputs:
        bsdf.inputs["Sheen Weight"].default_value = 0.06
        bsdf.inputs["Sheen Roughness"].default_value = 0.30
    if "Sheen Tint" in bsdf.inputs:
        bsdf.inputs["Sheen Tint"].default_value = (*rgb, 1.0)
    if "Coat Weight" in bsdf.inputs:
        bsdf.inputs["Coat Weight"].default_value = 0.0
    links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    # 股线：沿针脚方向的细条纹凹凸
    coord = nodes.new("ShaderNodeTexCoord"); coord.location = (-800, -200)
    wave = nodes.new("ShaderNodeTexWave"); wave.location = (-600, -200)
    wave.wave_type = 'BANDS'
    wave.bands_direction = 'DIAGONAL'
    wave.wave_profile = 'SIN'
    wave.inputs["Scale"].default_value = 900.0
    wave.inputs["Distortion"].default_value = 0.6
    wave.inputs["Detail"].default_value = 1.0
    links.new(coord.outputs["Object"], wave.inputs["Vector"])

    bump = nodes.new("ShaderNodeBump"); bump.location = (-300, -250)
    bump.inputs["Strength"].default_value = 0.28
    bump.inputs["Distance"].default_value = 0.00004
    links.new(wave.outputs["Color"], bump.inputs["Height"])
    links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    return mat


# ============================================================
# 4. 灯光 / 相机 / 渲染
# ============================================================

def build_lighting():
    scene = bpy.context.scene

    world = bpy.data.worlds.new("W-Studio")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes["Background"]
    bg.inputs["Color"].default_value = (0.045, 0.048, 0.055, 1.0)
    bg.inputs["Strength"].default_value = 0.55

    def area(name, loc, size, energy, rot):
        d = bpy.data.lights.new(name, 'AREA')
        d.energy = energy
        d.size = size
        d.shape = 'SQUARE'
        o = bpy.data.objects.new(name, d)
        o.location = loc
        o.rotation_euler = rot
        bpy.context.collection.objects.link(o)
        return o

    w = (NX + MARGIN_CELLS * 2) * CELL
    span = max(w, (NY + MARGIN_CELLS * 2) * CELL)

    # 左右对称布光：原先单侧主光把左半边的浅粉针脚打到过曝成白色，
    # 渲出来看着像「左边几格颜色不对」。改成关于 X=0 严格镜像的一对柔光，
    # 再补一盏正上方光提亮线身的圆润感 —— 这样左右两侧的明暗完全一致。
    area("LIGHT-Key-L", (-span * 0.95, span * 0.42, span * 0.80),
         span * 1.5, 2.1, (math.radians(50), 0, math.radians(-52)))
    area("LIGHT-Key-R", (span * 0.95, span * 0.42, span * 0.80),
         span * 1.5, 2.1, (math.radians(50), 0, math.radians(52)))
    # 正上方柔光：给绣线顶部一条均匀高光，不偏左也不偏右
    area("LIGHT-Top", (0.0, span * 0.12, span * 1.15),
         span * 1.7, 1.6, (0.0, 0.0, 0.0))
    # 轮廓光：从正后方勾出针脚高度
    area("LIGHT-Rim", (0.0, -span * 1.05, span * 0.45),
         span * 1.4, 1.1, (math.radians(112), 0, 0.0))


def build_cameras():
    scene = bpy.context.scene
    w = (NX + MARGIN_CELLS * 2) * CELL
    h = (NY + MARGIN_CELLS * 2) * CELL

    CLIP_START, CLIP_END = 0.0002, 10.0

    # 正面正交：紧框图案，用于和参考图逐格比对
    pat_w, pat_h = NX * CELL, NY * CELL
    cam_d = bpy.data.cameras.new("CAM-TopOrtho")
    cam_d.type = 'ORTHO'
    cam_d.ortho_scale = max(pat_w, pat_h) * 1.06
    cam_d.clip_start, cam_d.clip_end = CLIP_START, CLIP_END
    cam_o = bpy.data.objects.new("CAM-TopOrtho", cam_d)
    cam_o.location = (0, 0, 0.05)
    cam_o.rotation_euler = (0, 0, 0)
    bpy.context.collection.objects.link(cam_o)

    # 整幅正方：看布面留边与绣片的整体比例
    cam_f_d = bpy.data.cameras.new("CAM-FullTop")
    cam_f_d.type = 'ORTHO'
    cam_f_d.ortho_scale = max(w, h) * 1.06
    cam_f_d.clip_start, cam_f_d.clip_end = CLIP_START, CLIP_END
    cam_f_o = bpy.data.objects.new("CAM-FullTop", cam_f_d)
    cam_f_o.location = (0, 0, 0.05)
    cam_f_o.rotation_euler = (0, 0, 0)
    bpy.context.collection.objects.link(cam_f_o)

    # 3/4 视角：看绣线的厚度与拱起
    cam2_d = bpy.data.cameras.new("CAM-ThreeQuarter")
    cam2_d.lens = 85
    cam2_d.clip_start, cam2_d.clip_end = CLIP_START, CLIP_END
    cam2_o = bpy.data.objects.new("CAM-ThreeQuarter", cam2_d)
    dist = max(w, h) * 2.15
    cam2_o.location = (dist * 0.44, -dist * 0.72, dist * 0.62)
    cam2_o.rotation_euler = (math.radians(58), 0, math.radians(31))
    bpy.context.collection.objects.link(cam2_o)

    # 极近特写：验证单枚针脚的叠压关系
    cam3_d = bpy.data.cameras.new("CAM-Macro")
    cam3_d.lens = 100
    cam3_d.clip_start, cam3_d.clip_end = CLIP_START, CLIP_END
    cam3_o = bpy.data.objects.new("CAM-Macro", cam3_d)
    cam3_o.location = (w * 0.06, -h * 0.12, h * 0.22)
    cam3_o.rotation_euler = (math.radians(24), 0, math.radians(6))
    bpy.context.collection.objects.link(cam3_o)

    return {"top": cam_o, "full": cam_f_o, "threequarter": cam2_o, "macro": cam3_o}


def setup_render(engine="CYCLES", samples=64, res=(1400, 1400)):
    scene = bpy.context.scene
    # EEVEE 在 --background 下拿不到 Metal/GL 上下文，会渲染出纯背景色，必须用 Cycles
    scene.render.engine = 'CYCLES'
    scene.cycles.samples = samples
    scene.cycles.use_denoising = True
    try:
        scene.cycles.max_bounces = 6
        scene.cycles.transmission_bounces = 4
        scene.cycles.device = 'GPU'
    except Exception:
        pass
    scene.render.resolution_x, scene.render.resolution_y = res
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = False
    scene.render.image_settings.file_format = 'PNG'
    # Standard 而非 Filmic/AgX：绣线的白与浅粉只差一点，需要可预测的线性映射才分得开
    scene.view_settings.view_transform = 'Standard'
    scene.view_settings.look = 'None'
    scene.view_settings.exposure = 0.0   # 由 calibrate_exposure() 实测后设定


def calibrate_exposure(cam_obj, target_srgb=245, iters=10):
    """
    自动测光（迭代版）：直接读渲染出来的 sRGB 图，量最亮 1% 的亮度，
    按 2 的幂关系回推曝光，迭代几次收敛到 target_srgb。

    为什么必须做：浅粉和白的反照率只差一点，光一强两者一起削顶成纯白，
    图案就会读成「好几格颜色不对」；光一弱又整体发灰。必须落在窄窗口里。
    """
    import numpy as np

    scene = bpy.context.scene
    scene.camera = cam_obj
    scene.render.resolution_x, scene.render.resolution_y = 200, 176
    tmp = f"{OUT_DIR}/_probe.png"

    def srgb_to_linear(c):
        c = c / 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    E = scene.view_settings.exposure
    for step in range(iters):
        scene.view_settings.exposure = E
        scene.render.filepath = tmp
        bpy.ops.render.render(write_still=True)
        # Blender 自带 Python 没有 PIL；用 bpy 读回并置为 Non-Color，
        # 这样 pixels 拿到的是 PNG 里存的 sRGB 原值，避免双重色彩空间转换
        img = bpy.data.images.load(tmp)
        img.colorspace_settings.name = 'Non-Color'
        w, h = img.size
        arr = np.array(img.pixels[:], dtype=float).reshape(h, w, 4)[:, :, :3] * 255.0
        bpy.data.images.remove(img)
        mx = arr.max(axis=2)
        thr = np.percentile(mx, 99)
        top = arr[mx >= thr].mean(axis=0).max()
        if top >= 254.5:
            E -= 1.5            # 削顶了，先退一档再量
            continue
        cur_lin = srgb_to_linear(top)
        want_lin = srgb_to_linear(target_srgb)
        if cur_lin <= 1e-6:
            E += 1.5
            continue
        delta = math.log2(want_lin / cur_lin)
        E += delta
        if abs(delta) < 0.08:
            break
    scene.view_settings.exposure = round(E, 2)
    scene.render.resolution_x, scene.render.resolution_y = RES
    print(f"CALIB exposure={scene.view_settings.exposure} brightest_srgb~{top:.0f}")
    return scene.view_settings.exposure


def shoot(cam_obj, path, res=(1400, 1400)):
    scene = bpy.context.scene
    scene.camera = cam_obj
    scene.render.resolution_x, scene.render.resolution_y = res
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    return path


# ============================================================
# 5. 主流程
# ============================================================

import sys

ARGV = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []


def _arg(flag, default=None):
    if flag in ARGV:
        return ARGV[ARGV.index(flag) + 1]
    return default


# 输出目录：显式 --out 优先，其次环境变量，最后当前工作目录。
# 不要写死绝对路径——项目目录被挪动/整理过一次，脚本当场就报找不到路径。
OUT_DIR = _arg("--out") or os.environ.get("STITCH_OUT") or os.getcwd()
NAME = _arg("--name", "stitch")

# 网格：--grid 文件优先（. 空 / W / P / R），否则用脚本里的 GRID_SRC
_grid_file = _arg("--grid")
if _grid_file:
    _rows = [r.strip() for r in open(_grid_file) if r.strip()]
    _n = max(len(r) for r in _rows)
    GRID_SRC = [r.ljust(_n, ".") for r in _rows]

QUICK = "--quick" in ARGV
if "--inset" in ARGV:
    INSET = float(_arg("--inset"))
SUFFIX = _arg("--suffix", "_quick" if QUICK else "")

# 单色/配色覆盖：--thread-color RRGGBB 把全部针脚改成同一个颜色（0 号槽，即 W）。
# 单色格点图（一张黑白 X 图）走这条路，不必去改脚本里的调色板。
# --fabric-color RRGGBB 改布底。注意这两个是**sRGB**，这里按反线性化转成线性 albedo，
# 因为渲染用 Standard view transform + 自动测光，albedo 近似等于输出线性值。
def _hex(v):
    v = v.lstrip("#")
    srgb = [int(v[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
    lin = [(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4) for c in srgb]
    return tuple(lin)


_tc = _arg("--thread-color")
if _tc:
    _rgb = _hex(_tc)
    THREAD_COLORS = {k: _rgb for k in THREAD_COLORS}

_fc = _arg("--fabric-color")
if _fc:
    FABRIC_DARK = (*_hex(_fc), 1.0)

# 网格尺寸必须在 --grid 覆盖之后才算（见文件开头那条注释）
NY = len(GRID_SRC)
NX = len(GRID_SRC[0])
_widths = {len(r) for r in GRID_SRC}
if len(_widths) != 1:
    print("WARN 网格行宽不一致 %s，按最长行补 '.'" % sorted(_widths))
    GRID_SRC = [r.ljust(NX, ".") for r in GRID_SRC]

# 分辨率必须跟着网格长宽比走。Blender 的 ortho_scale 作用在**较长那条边**上，
# 所以给一个方形图案配 640×568 这种横向分辨率，竖向视野会比图案矮，底下的行直接被裁掉
# ——验收时表现为「下半部分整片判空」，很容易误判成建模错。
def _res(base):
    if NX >= NY:
        return (base, max(1, round(base * NY / NX)))
    return (max(1, round(base * NX / NY)), base)


SAMPLES = 24 if QUICK else 96
RES = _res(640 if QUICK else 1400)


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    reset_scene()

    cloth = build_cloth()
    cloth.data.materials.append(cloth_material())

    stitches, counts = build_stitches()
    for ch in ("W", "P", "R"):
        stitches.data.materials.append(thread_material(f"MAT-Thread-{ch}", THREAD_COLORS[ch]))

    # 面数材料索引：按每个面所在针脚的格子颜色重设（构建时已按顺序写入）
    build_lighting()
    cams = build_cameras()
    setup_render(samples=SAMPLES)
    calibrate_exposure(cams["top"])

    suffix = SUFFIX
    shots = {
        "top": shoot(cams["top"], f"{OUT_DIR}/01_top_ortho{suffix}.png", RES),
        "full": shoot(cams["full"], f"{OUT_DIR}/01b_full_top{suffix}.png", RES),
        "threequarter": shoot(cams["threequarter"], f"{OUT_DIR}/02_three_quarter{suffix}.png", (RES[0], RES[0])),
        "macro": shoot(cams["macro"], f"{OUT_DIR}/03_macro{suffix}.png", (RES[0], RES[0])),
    }

    report = {
        "grid": f"{NX}x{NY}",
        "stitches": counts,
        "total_stitches": sum(counts.values()),
        "cloth_mm": [round((NX + MARGIN_CELLS * 2) * CELL * 1000, 1),
                     round((NY + MARGIN_CELLS * 2) * CELL * 1000, 1)],
        "cell_mm": round(CELL * 1000, 2),
        "thread_d_mm": round(THREAD_R * 2000, 2),
        "faces": {"cloth": len(cloth.data.polygons), "stitches": len(stitches.data.polygons)},
        "verts": {"cloth": len(cloth.data.vertices), "stitches": len(stitches.data.vertices)},
        "shots": shots,
    }
    with open(f"{OUT_DIR}/report.json", "w") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print("REPORT " + json.dumps(report, ensure_ascii=False))

    # 保存工程
    bpy.ops.wm.save_as_mainfile(filepath=f"{OUT_DIR}/{NAME}.blend")

    # 导出 GLB（给 three.js 用）：只导几何体，不带相机灯光
    bpy.ops.object.select_all(action='DESELECT')
    for name in ("GEO-Cloth", "GEO-Stitches"):
        o = bpy.data.objects.get(name)
        if o:
            o.select_set(True)
    glb = f"{OUT_DIR}/{NAME}.glb"
    bpy.ops.export_scene.gltf(
        filepath=glb,
        export_format='GLB',
        use_selection=True,
        export_apply=True,
        export_yup=True,
        export_normals=True,
        export_texcoords=True,
        export_materials='EXPORT',
    )
    size_kb = round(os.path.getsize(glb) / 1024, 1)
    print("GLB " + json.dumps({"path": glb, "kb": size_kb}))


main()
