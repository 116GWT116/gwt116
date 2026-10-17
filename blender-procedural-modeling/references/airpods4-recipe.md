# AirPods 4（降噪版）高精度建模 — worked example

复刻真实产品并导出网页 GLB 的完整实例（2026-09）。脚本在 `/tmp/ap4_step1~4.py` + 幂等 runner，输出 `~/Desktop/临时文件/05-3D建模/airpods4/`。

## 实测尺寸（Apple 官方 spec，勿凭记忆）

| 部件 | 尺寸 (mm) | 备注 |
|---|---|---|
| 耳机（每只） | 高 30.2 × 宽 18.3 × 厚 18.1 | 4.3 g，开放式（无硅胶套） |
| 充电盒（降噪版） | 高 46.2 × 宽 50.1 × 厚 21.2 | 34.7 g，盒底有扬声器（Find My）+ 无线充电；非降噪版 32.3 g 仅 USB-C |

## 反推的剖面参数

- 盒正面轮廓 = 圆角矩形 50.1×46.2，正面圆角 `CASE_R_FRONT=13.5mm`、侧面 `CASE_R_SIDE=8.6mm`；分缝线距顶 45.5% → `z_seam = +2.08mm`。
- 盒横截面超椭圆指数 `CASE_N`：5.0 显「太方」，3.5 圆润。
- 耳机侧视剖面（`t`=距顶 %，`w`=行宽占最宽处 %，`c`=轮廓中心 %），两官方图互印证一致到 ~1%：

```
t:    0     4     8    12    16    20    24    28    32    36    40    44    48    52    56    60-92   100
w:  0.055 0.458 0.642 0.771 0.871 0.941 0.967 1.000 0.985 0.948 0.886 0.801 0.686 0.520 0.380  0.37   0.118
c:  0.42  0.43  0.44  0.45  0.47  0.48  0.48  0.50  0.51  0.51  0.52  0.54  0.56  0.58  0.50   0.50   0.51
```

- 耳机柄起始 `t≈0.545`；柄截面 6.7mm（深）× 4.85mm（宽），横截面指数 2.55。
- 耳机在盒内**倾斜**：顶部向外、柄部向内，绕 Y 各 ±0.13 rad（不是垂直）。

## 脚本结构（defs 文件 + 显式 run()，幂等）

- `step1`：场景准备 + 材质 + 盒壳（`case_shell`：圆角矩形轮廓 + 超椭圆截面沿 z 放样）。
- `step2`：耳机放样（`bud_section(t)` 返回 `(y_min, y_max, hw_x, n_in, n_out)`，沿 z 桥接成体）。
- `step3`：耳机细节（出音口/调压孔/柄麦克风网罩/充电触点 = 布尔挖槽 + 深色椭球面）、装配两耳机、挖盒内腔（耳机轮廓当刀）、铰链/LED/USB-C/扬声器孔/背面按钮。
- `step4`：材质疑点归一 → 细节 join 进主体 → 盒盖原点挪到铰链轴 → 层级 → 灯光相机 → 渲染 + 导出 GLB。
- runner 开头 `select_all + delete + 清 orphan data` 保证重跑幂等。

## 铰链原点（开盖动画的关键）

盒盖对象原点设到铰链轴，three.js 里转 `Case_Lid` 节点即开盖：

```python
lid.select_set(True)
bpy.context.scene.cursor.location = (0, CASE_D/2 - 1.3*MM, z_seam)   # 贴背、不外凸
bpy.ops.object.origin_set(type="ORIGIN_CURSOR")
lid.rotation_euler = (math.radians(-104), 0, 0)   # 负值=向后掀
```

## GLB 导出要点

- 层级 `AirPods4_Root → Case_Body → (Case_Lid, Bud_L, Bud_R)`；材质 7 种（gloss 白 coat=0.65 / matte / metal / mesh 黑 / gold / led 发光 / dark 腔体）。
- 导出前**删掉**地板/灯光/相机（`hide_render` 挡不住导出）。
- 面数：盒身 ~9k + 盒盖 ~7.5k + 耳机 ~8.8k×2 ≈ 3.3 万面；Draco + MeshOpt 库已随 Blender 可用。

## 数值验证

正交 Workbench FLAT 渲染 → 阈值提轮廓 → 与参考图逐点比对：盒正面中段（5–95% 高）偏差 <2%，最顶/最底圆角 ~12%（圆角比参考略小，可调 `CASE_R_FRONT`）。

## 提升精度的其它路线（调研结论）

- **blender-mcp 已内置 3 个「AI 生 3D」通道**：Sketchfab 搜索/下载、腾讯 Hunyuan3D、Hyper3D Rodin —— 在 Blender 侧边栏 `N → MCP for Blender` 面板勾选 + 填 API key 即用（默认 disabled）。质量 > 手搓放样，但需 key 或独立 GPU。
- 图生 3D 开源 SOTA：Tencent `Hunyuan3D-2`(★14.8k)/`2.1`、Microsoft `TRELLIS.2`(★11.1k)；CAD 精确建模：`hlorus/CAD_Sketcher`(★3.4k)；生成后优化：`blender-model-optimizer`、`gltf-transform`。
