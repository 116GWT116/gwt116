#!/usr/bin/env python3
"""
渲染验收：把渲染图当成一张新照片，用**同一套**反演算法读出网格，
再与源网格逐格 diff、逐格镜像自比。

原则：不报「像不像」，只报数字。

用法
----
  python3 verify_readback.py 渲染.png --grid grid.txt
  python3 verify_readback.py 渲染.png --grid grid.txt --photo 原照片.jpg --crop 242,998,981,1632
  python3 verify_readback.py 渲染.png --grid grid.txt --out readback.txt --strict

--photo 会额外跑一遍「源照片 vs 源网格」，这是**分类器自检**：
若分类器在已知标签上都成片判错，它对渲染的判决也不算数。

退出码：0 = 全对（或未加 --strict）；1 = 有差异且加了 --strict。
"""
import argparse
import sys

import numpy as np
from PIL import Image
from scipy import ndimage

import calibrate_lattice as CL


def read_grid(path):
    rows = [r.rstrip("\n") for r in open(path) if r.strip()]
    n = max(len(r) for r in rows)
    return [r.ljust(n, ".") for r in rows]


def normalise(rows):
    """只把**未知**的针脚字符（如单色格点图里的 'X'）统一成 'W'。

    绝不能无差别地把所有非空格都改成 'W'——那会把源网格里的 P/R 标签一起抹掉，
    然后比对时出现成片「W→P」「W→R」的假差异（实测把 99.7% 打成 86.8%）。
    """
    known = set(".WPR")
    return ["".join(c if c in known else "W" for c in r) for r in rows]


def fit_image(arr):
    ink, info = CL.ink_mask(arr)
    pts = CL.feature_points(ink)
    if len(pts) < 12:
        raise SystemExit("特征点太少（%d）：针脚没渲出来，或构图把图案裁掉了" % len(pts))
    cell, fit, _, _ = CL.search_cell(pts)
    return cell, fit, ink, info


def readback(arr, ink, fit, nx, ny, cover_thr=0.30, pad=2):
    """按源网格的尺寸取格，四周多取 `pad` 格。

    多取的理由跟 `grid_extent` 一样：拟合出的原点可能比真实图案原点向内偏一格，
    留出余量后由 align() 通过平移找回来。不加余量就只能靠猜。
    返回 (rows, stats, i0, j0)：i0/j0 是这块 padded 网格对应到拟合坐标系的起始格号。
    """
    ij = fit["ij"][fit["keep"]]
    i0 = int(np.floor(ij[:, 0].min())) - pad
    j0 = int(np.floor(ij[:, 1].min())) - pad
    ext = (i0, i0 + nx - 1 + 2 * pad, j0, j0 + ny - 1 + 2 * pad)
    cells, stats = CL.classify_cells(arr, ink, fit["o"], fit["v1"], fit["v2"], ext,
                                     cover_thr=cover_thr)
    return CL.cells_to_rows(cells, ext), stats, i0, j0


def align(src, got):
    """src 在 got 里滑动对齐，取一致率最高的那个偏移。

    不先对齐直接比，会把「整体偏一格」放大成满屏差异（实测能刷出上百处假差异）。
    返回 (一致率, dy, dx)，`got[dy:dy+ny][dx:dx+nx]` 就是对齐后的窗口。
    """
    ny, nx = len(src), len(src[0])
    gy, gx = len(got), len(got[0])
    best = (0.0, 0, 0)
    for dy in range(0, max(1, gy - ny + 1)):
        for dx in range(0, max(1, gx - nx + 1)):
            s = 0
            for j in range(ny):
                row_s = src[j]
                row_g = got[dy + j]
                for i in range(nx):
                    if row_s[i] == row_g[dx + i]:
                        s += 1
            frac = s / (nx * ny)
            if frac > best[0]:
                best = (frac, dy, dx)
    return best


def report(name, src, got, verbose=True):
    frac, dy, dx = align(src, got)
    ny, nx = len(src), len(src[0])
    win = [row[dx:dx + nx] for row in got[dy:dy + ny]]

    bad = [(j, i, src[j][i], win[j][i])
           for j in range(ny) for i in range(nx) if src[j][i] != win[j][i]]

    asym_src = CL.symmetry(src)
    asym_got = CL.symmetry(win)

    print("【%s】逐格一致 %.1f%%（对齐偏移 dy=%+d dx=%+d）"
          % (name, frac * 100, dy, dx))
    print("  源网格镜像不对称 %d 处%s"
          % (len(asym_src), "" if not asym_src else "：" + str(asym_src[:6])))
    print("  回读镜像不对称 %d 处%s"
          % (len(asym_got), "" if not asym_got else "：" + str(asym_got[:6])))

    if bad:
        kinds = {}
        for _, _, a, b in bad:
            key = "%s→%s" % (a, b)
            kinds[key] = kinds.get(key, 0) + 1
        print("  差异 %d 格，类型分布 %s" % (len(bad), dict(sorted(kinds.items()))))
        if verbose:
            print("  差异格 %s%s" % (bad[:20], " …" if len(bad) > 20 else ""))
    else:
        print("  差异格：无")
    return len(bad), asym_got, asym_src


def symmetry_axis(fit, i0, j0, dy, dx, nx, ny):
    """对称轴 = 对齐后窗口的中心格的中心点（像素坐标）。

    直接用 fit 的 o（那是某个格子的中心）加减会差半格到一格，
    轴偏 0.2 px 就会在针脚边缘造出成片假差异，所以必须按「实际比对的窗口」算。
    """
    return (fit["o"]
            + (i0 + dx + (nx - 1) / 2.0) * fit["v1"]
            + (j0 + dy + (ny - 1) / 2.0) * fit["v2"])


def mirror_scan(arr, center, span=1.5, blur=3.0):
    """像素级镜像自差——只作辅助证据，不能当对称性的判决依据。

    Cycles 逐像素噪点独立，原始镜像差能到 12/255、看着像「几何不对称」，
    所以先高斯模糊再比；镜像轴也要小范围扫一遍，轴偏 0.2 px 就会在针脚边缘
    造出成片假差异。真正的判决靠格级 diff。
    """
    ax0 = float(center[0])
    lum = ndimage.gaussian_filter(arr.astype(np.float32).mean(axis=2), blur)
    H, W = lum.shape
    xs = np.arange(W, dtype=np.float32)
    best = None
    for dax in np.arange(-span, span + 1e-9, 0.05):
        ax = ax0 + dax
        sx = np.clip(2 * ax - xs, 0, W - 1)
        i0 = np.floor(sx).astype(int)
        i1 = np.minimum(i0 + 1, W - 1)
        t = (sx - i0)[None, :]
        mir = lum[:, i0] * (1 - t) + lum[:, i1] * t
        m = (lum > 50) | (mir > 50)
        if not m.any():
            continue
        d = float(np.abs(lum - mir)[m].mean())
        if best is None or d < best[1]:
            best = (dax, d)
    if best is None:
        return None
    return dict(axis_offset=best[0], mean_abs_diff=best[1])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("render")
    ap.add_argument("--grid", required=True, help="源网格 txt")
    ap.add_argument("--photo", help="源照片：给分类器做自检")
    ap.add_argument("--crop", help="源照片的裁切框 x0,y0,x1,y1")
    ap.add_argument("--out", help="把回读网格写到这个文件")
    ap.add_argument("--cover", type=float, default=0.30, help="判占用的针脚像素占比下限")
    ap.add_argument("--strict", action="store_true", help="有差异时以状态码 1 退出")
    a = ap.parse_args()

    src = normalise(read_grid(a.grid))
    ny, nx = len(src), len(src[0])
    print("源网格 %d 列 × %d 行" % (nx, ny))

    # —— 先验分类器：拿已知标签的图跑一遍 ——
    if a.photo:
        ph = np.asarray(Image.open(a.photo).convert("RGB")).astype(float)
        if a.crop:
            x0, y0, x1, y1 = [int(v) for v in a.crop.split(",")]
            ph = ph[y0:y1, x0:x1]
        _, fph, iph, _ = fit_image(ph)
        ph_rows, _, _, _ = readback(ph, iph, fph, nx, ny, a.cover)
        n_bad, asym, _ = report("分类器自检 · 源照片 vs 源网格", src, ph_rows)
        if n_bad > 0.05 * nx * ny:
            print("  ⚠ 分类器在已知标签上就成片判错——先修分类器，别去动材质或几何")
        if asym:
            print("  （上面这 %d 处不对称是原件串针/漏针。要保持「整幅对称」就在源网格里归一；"
                  "要忠实复刻原件就留着——但必须告诉用户你改的是原件瑕疵）" % len(asym))
        print()

    # —— 渲染验收 ——
    arr = np.asarray(Image.open(a.render).convert("RGB")).astype(float)
    cell, fit, ink, info = fit_image(arr)
    d = CL.describe(fit)
    got, stats, gi0, gj0 = readback(arr, ink, fit, nx, ny, a.cover)
    print("渲染格距 %.3f × %.3f px（残差 %.3f px），布色 %s，前景阈值 %.0f"
          % (d["cell_w"], d["cell_h"], d["median_resid"],
             np.round(info["fabric"]).astype(int), info["dist_thr"]))
    n_bad, asym, asym_src = report("渲染 vs 源网格", src, got)
    frac, dy, dx = align(src, got)

    ms = mirror_scan(arr, symmetry_axis(fit, gi0, gj0, dy, dx, nx, ny))
    if ms:
        print("  像素镜像自差（3px 模糊）：轴偏 %+.2f px，平均差 %.2f/255"
              % (ms["axis_offset"], ms["mean_abs_diff"]))
        print("    参考：< 4 视为对称；> 8 要查光照/材质是否左右不等（别先改几何）")

    if a.out:
        with open(a.out, "w") as f:
            f.write("\n".join(got) + "\n")
        print("  回读网格已写出 %s" % a.out)

    # 判决分三档：模型自己把图案搞不对称 ≠ 源本身就不对称
    src_pairs = {(j, i) for j, i, _, _ in asym_src}
    got_pairs = {(j, i) for j, i, _, _ in asym}
    introduced = got_pairs - src_pairs
    inherited = got_pairs & src_pairs

    print()
    if n_bad == 0 and not introduced:
        if inherited:
            print("结论：回读与源 100%% 一致；其中 %d 处不对称来自源网格本身（原件瑕疵），"
                  "模型忠实复刻、未新增问题" % len(inherited))
        else:
            print("结论：全对 —— 可交付")
        ok = True
    else:
        print("结论：未通过（%d 格差异 / 模型新增 %d 处不对称）"
              % (n_bad, len(introduced)))
        if introduced:
            print("  新增的不对称点：%s" % sorted(introduced)[:10])
        ok = False
    return 0 if (ok or not a.strict) else 1


if __name__ == "__main__":
    sys.exit(main())
