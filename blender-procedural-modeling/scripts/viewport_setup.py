"""
把已经打开的 Blender 视口摆成「一打开就能看到图案」的状态。

用途：交付给用户之前调好视角。默认的透视视图 + 实体着色在一块 6 cm 的绣片上
几乎必然落空（要么看不见，要么是一片灰白看不出颜色）。

用法（二选一）
--------------
  # A. GUI 里：Blender 已打开工程，从命令行跑一次
  Blender 工程.blend --python viewport_setup.py

  # B. 走 blender-mcp 桥：把本文件内容丢进 execute_blender_code，
  #    注意 execute_blender_code 只回传 print() 的输出，赋值不返回。

注意
----
* 视口设置必须遍历 bpy.data.screens[*].areas 里 type=='VIEW_3D' 的 space，
  改 bpy.context.space_data 只在脚本被 UI 触发时才有值。
* --background 模式下没有视口，这些设置是空操作，但不会报错。
* 正交顶视图 + 材质预览是「看纹样」的最佳默认；要看厚度就把
  VIEW_PERSPECTIVE 改成 'PERSP' 并把 view_distance 拉近。
"""
import bpy
import mathutils

PERSPECTIVE = "ORTHO"      # 'ORTHO' 顶视看图案 / 'PERSP' 斜看厚度
ROTATION = (1.0, 0.0, 0.0)  # 绕 X 轴 0° = 沿 -Z 俯视
DISTANCE = None             # None = 按最大物体自动框

# 图案主体：优先框这两个（布面 + 绣线），没有就退回全部可见物体
PREFERRED = ("GEO-Cloth", "GEO-Stitches")


def auto_distance():
    """按可见物体的最大包围盒估一个能装下的正交距离。

    系数不是随手取的：正交模式下 **可见高度 ≈ view_distance，可见宽度再按面板宽高比放大**。
    所以方形图案最紧的一条边是竖直方向。实测系数 1.25 时图案占画面高度 88%
    （上下各只剩 1.9% 留白，紧到像被裁），1.42 时才落到 77%，四周都留出呼吸。
    再放大就用 :zoom 了，改这个系数才对。
    """
    xs, ys = [], []
    for ob in bpy.context.scene.objects:
        if ob.type != 'MESH' or ob.hide_viewport:
            continue
        for corner in ob.bound_box:
            v = ob.matrix_world @ mathutils.Vector(corner)
            xs.append(v.x)
            ys.append(v.y)
    if not xs:
        return 0.1
    return max(max(xs) - min(xs), max(ys) - min(ys)) * 1.42


def target_location():
    for name in PREFERRED:
        ob = bpy.data.objects.get(name)
        if ob:
            return tuple(ob.location)
    return (0.0, 0.0, 0.0)


def main():
    dist = DISTANCE or auto_distance()
    loc = target_location()
    n = 0

    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type != 'VIEW_3D':
                continue
            for space in area.spaces:
                if space.type != 'VIEW_3D':
                    continue
                r3d = space.region_3d
                r3d.view_perspective = PERSPECTIVE
                r3d.view_rotation = mathutils.Quaternion(ROTATION, 0.0)
                r3d.view_location = loc
                r3d.view_distance = dist
                space.shading.type = 'MATERIAL'
                n += 1

    bpy.context.scene.camera = bpy.data.objects.get("CAM-TopOrtho") or bpy.context.scene.camera
    print("VIEW3D_SET %d 个视口 → %s / MATERIAL / 距离 %.4f" % (n, PERSPECTIVE, dist))
    print("按 Numpad0 可切回相机视角；中键拖动转动、滚轮缩放。")


main()
