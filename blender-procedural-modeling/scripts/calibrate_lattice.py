#!/usr/bin/env python3
"""
格点定标 + 取色：从一张格点图案图片里反演针脚网格

  1. 格点坐标系 (origin, v1, v2)  —— 亚像素仿射拟合，不是靠数格子
  2. 每格是否有针脚 + 针脚是什么颜色
  3. 一个 .txt 网格                —— 直接喂给 build_stitch.py

输入可以是实物照片（深布亮线），也可以是印刷/屏幕上的黑白格点图（浅底暗线）：
针脚的「亮/暗」极性由脚本自动判定，不需要手动开关。

用法
----
  python3 calibrate_lattice.py 图.jpg --crop 242,998,981,1632 --out grid.txt
  python3 calibrate_lattice.py 图.jpg --crop 242,998,981,1632 --plot 定标.png
  python3 calibrate_lattice.py 图.jpg --crop ... --cell 26.8      # 已知格距时跳过搜索

--crop 是 `x0,y0,x1,y1`。不给 --cell 时脚本自己搜格距并打印评分解读。
"""
import argparse
import sys

import numpy as np
from PIL import Image
from scipy import ndimage

NOTE = "W 白 / P 浅粉 / R 玫红"


# ----------------------------------------------------------------------
# 0. 前景分离：把「针脚」从「布」里分出来
# ----------------------------------------------------------------------
def fabric_reference(img):
    """布是画面里面积最大的单一材质，所以每通道中位数就是布色。

    挑花照片里布占 ~75%、绣片渲染里布占 ~58%，都满足这个前提。
    比「取最亮/最暗」稳得多——不用管针脚是亮是暗。
    """
    return np.median(img.reshape(-1, 3), axis=0)


def otsu(vals, bins=96):
    """在「到布色的距离」这个一维分布上找前景/背景分界。"""
    vals = np.asarray(vals, float)
    hist, edges = np.histogram(vals, bins=bins)
    p = hist / max(hist.sum(), 1)
    c = (edges[:-1] + edges[1:]) / 2
    w0 = np.cumsum(p)
    w1 = 1 - w0
    m0 = np.cumsum(p * c) / np.maximum(w0, 1e-9)
    m1 = (np.cumsum(p * c)[-1] - np.cumsum(p * c)) / np.maximum(w1, 1e-9)
    return float(c[int(np.nanargmax(w0 * w1 * (m0 - m1) ** 2))])


def ink_mask(img, min_dist=25.0):
    """针脚像素掩码 = 「离布色足够远」的像素。

    这是整套流程里最关键的一步。不要用「亮度 > 某个值」来判针脚：
    同一块绣片上针脚的亮度可以差到 100 以上（白 255 / 浅粉 200 / 玫红 104），
    任何亮度阈值都会把深色那一类整片判空（实测 Otsu 亮度阈值 110 刚好切在玫红 104 上方，
    整片玫红消失）。改判「离布色多远」之后，不管针脚是亮是暗、是红是绿，
    只要它不是布色就算针脚；浅底暗线做的成品图也一样能判。
    """
    fab = fabric_reference(img)
    d = np.linalg.norm(img.astype(float) - fab, axis=2)
    thr = max(min_dist, otsu(d.ravel()))
    return d > thr, dict(fabric=fab, dist_thr=thr)


# ----------------------------------------------------------------------
# 1. 定标：X 形特征点 → 仿射拟合
# ----------------------------------------------------------------------
def feature_points(mask, arm_d=(3, 6, 9), nms=28, min_peak=4.0):
    """找「中心是针脚 + 四条对角线也是针脚」的点，也就是十字针脚的中心。

    只看针脚像素会把每根线都当候选；要求四个对角方向同时成立，就只剩中心。
    arm_d 是探测半径（像素），要和格距同量级——格距 27 px 时 3/6/9 正好落在臂上。
    """
    m = mask.astype(np.float32)

    def shift(a, dy, dx):
        out = np.zeros_like(a)
        ys0, ys1 = max(0, -dy), min(a.shape[0], a.shape[0] - dy)
        xs0, xs1 = max(0, -dx), min(a.shape[1], a.shape[1] - dx)
        out[ys0:ys1, xs0:xs1] = a[ys0 + dy:ys1 + dy, xs0 + dx:xs1 + dx]
        return out

    feat = np.ones_like(m)
    for d in arm_d:
        feat = feat * (shift(m, -d, -d) + shift(m, -d, d)
                       + shift(m, d, -d) + shift(m, d, d))
    feat = ndimage.gaussian_filter(feat, 3.0)

    mx = ndimage.maximum_filter(feat, size=nms)
    ys, xs = np.where((feat == mx) & (feat > min_peak))

    pts = []
    for k in np.argsort(-feat[ys, xs]):
        p = np.array([xs[k], ys[k]], float)
        if all(np.hypot(*(p - q)) > nms for q in pts):
            pts.append(p)
    return np.array(pts) if pts else np.zeros((0, 2))


def fit_affine(pts, cell_guess, max_iter=80, tol=0.30):
    """把特征点拟合到 p = o + i*v1 + j*v2。

    每轮：投影到整数格 → 丢掉残差大的点（串针、被裁掉半边、非针脚的点）
    → 最小二乘重解。收敛后残差中位数会落到 0.1 px 量级。
    """
    o = pts.min(axis=0).astype(float)
    v1 = np.array([cell_guess, 0.0])
    v2 = np.array([0.0, cell_guess])

    ij, resid = None, np.full(len(pts), np.inf)
    keep = np.zeros(len(pts), bool)
    for _ in range(max_iter):
        M = np.array([v1, v2]).T
        ij = (pts - o) @ np.linalg.inv(M).T
        ijr = np.round(ij)
        resid = np.linalg.norm(ij - ijr, axis=1)
        keep = resid < tol
        if keep.sum() < 8:
            break
        A = np.hstack([np.ones((keep.sum(), 1)), ijr[keep]])
        sol, *_ = np.linalg.lstsq(A, pts[keep], rcond=None)
        o, v1, v2 = sol[0], sol[1], sol[2]

    return dict(o=o, v1=v1, v2=v2, keep=keep, resid=resid, ij=ij, n_pts=len(pts))


def search_cell(pts, lo=10.0, hi=80.0, step=0.5, resid_tol=0.25,
                min_cover=0.30, rel_cover=0.40):
    """格距搜索有三个坑，判据要一次堵住：

    ① **子谐波**（更常见）：真格距的 1/2 同样让所有点落在整数格上，内点甚至更多。
       实测照片 26.87 的 1/2 = 13.43 能解释 99% 的点、真格距只有 91%；
       渲染 48.9 的 1/2 = 24.5 能解释 75%、真格距只有 55%。**按内点数选必错**，
       算出来是两倍密的假网格，往后每一步全错。
    ② **漂移/超谐波**：格距取太大时多数点被丢掉，少数点被最小二乘拉出歪斜的基，
       残差反而「好看」（实测 64 px / 只剩 28 点）。
    ③ **初始值病理**：某些格距下第一轮投影会把点全甩出去，只剩 1 个内点
       （实测渲染 49.0 就是这样）——这类候选必须靠内点数下限筛掉，不能当结果。

    真正稳定的判据是**残差**：把点对齐到整数格后，只有真格距能让残差掉到 0.05
    以下（照片 0.034 vs 半格 0.068；渲染 0.010 vs 半格 0.065）。
    所以：先按内点数下限筛掉漂移解与病理解，再取**残差最小**；
    残差打平则取**更大**格距（避免落在子谐波上）。
    """
    cands = []
    for c in np.arange(lo, hi + 1e-9, step):
        f = fit_affine(pts, c)
        k = int(f["keep"].sum())
        if k < 8 or k < min_cover * len(pts):
            continue
        r = float(np.median(f["resid"][f["keep"]]))
        if r < resid_tol:
            cands.append((k, c, f, r))
    if not cands:
        raise SystemExit("所有候选格距都拟合失败，检查 --crop 是否框住了图案")

    kmax = max(t[0] for t in cands)
    stable = [t for t in cands if t[0] >= rel_cover * kmax] or cands
    k, c, f, r = min(stable, key=lambda t: (round(t[3], 3), -t[1]))
    return c, f, k, r


def describe(fit):
    v1, v2 = fit["v1"], fit["v2"]
    cw, ch = float(np.hypot(*v1)), float(np.hypot(*v2))
    rot = float(np.degrees(np.arctan2(v1[1], v1[0])))
    cosang = np.clip(np.dot(v1, v2) / (cw * ch), -1, 1)
    r = fit["resid"][fit["keep"]]
    return dict(cell_w=cw, cell_h=ch, rot=rot,
                skew=float(90.0 - np.degrees(np.arccos(cosang))),
                inliers=int(fit["keep"].sum()), n_pts=fit["n_pts"],
                median_resid=float(np.median(r)) if len(r) else float("nan"))


def grid_extent(fit, pad=2):
    """网格范围取自内点的整数格坐标，再向四周外扩 `pad` 格。

    为什么必须外扩：特征点偶尔会漏掉最外圈的针脚（边缘被裁、对比度低），
    这时内点的最小格坐标就已经往里缩了一格，光靠 trim_empty_border 补不回来
    ——它只能删空边界，不能把已经切掉的图案长回来（实测因此把 27×23 读成 26×22，
    整个图案错位一格）。先多取两圈、再按实际占用裁掉空白，才是稳的。
    """
    ij = fit["ij"][fit["keep"]]
    i0, j0 = np.floor(ij.min(axis=0)).astype(int) - pad
    i1, j1 = np.ceil(ij.max(axis=0)).astype(int) + pad
    return i0, i1, j0, j1


# ----------------------------------------------------------------------
# 2. 取色：占用与颜色分开判
# ----------------------------------------------------------------------
def classify_cells(img, ink, o, v1, v2, extent,
                   cover_thr=0.30, chroma_lo=35, chroma_hi=115):
    """占用 = 格内针脚像素占比；颜色 = 那批针脚像素的彩度。

    A. **整格均色会判错色**。单枚针脚坐在底色上时均值被底拖到中灰，中灰到浅粉
       的距离比到白更近 → 孤立的白针脚成片判成粉（实测 621 格里错 30 格），
       看着像渲染崩了，其实渲染完全正确。所以颜色只取**针脚像素**的中位色。

    B. **占用阈值不能用亮度**。见 `ink_mask`：改判「离布色的距离」之后，
       阈值只需决定「这一格里针脚像素够不够多」，不再受针脚本身明暗影响。

    实测分离度：绣片渲染上针脚格占比 0.59–0.66、空格 ≤0.40；
    印刷格点图上 0.92 vs 0.00。
    """
    i0, i1, j0, j1 = extent
    H, W = img.shape[:2]
    r = max(2, int(float(np.hypot(*v1)) * 0.40))

    cells, stats = {}, {}
    for j in range(j0, j1 + 1):
        for i in range(i0, i1 + 1):
            c = o + i * v1 + j * v2
            x0, x1 = int(c[0] - r), int(c[0] + r + 1)
            y0, y1 = int(c[1] - r), int(c[1] + r + 1)
            if x0 < 0 or y0 < 0 or x1 > W or y1 > H:
                cells[(i, j)] = "."
                continue
            m = ink[y0:y1, x0:x1]
            frac = float(m.mean())
            stats[(i, j)] = frac
            if frac < cover_thr:
                cells[(i, j)] = "."
                continue
            px = img[y0:y1, x0:x1].reshape(-1, 3)[m.reshape(-1)].astype(float)
            med = np.median(px, axis=0)
            chroma = float(med.max() - med.min())
            if chroma < chroma_lo:
                cells[(i, j)] = "W"
            elif chroma > chroma_hi:
                cells[(i, j)] = "R"
            else:
                cells[(i, j)] = "P"
    return cells, stats


def trim_empty_border(cells, extent):
    """两侧全空的边界行/列不算图案——否则网格会多出 1 列，
    建出来绣片边上空一条，视觉上像是「右边少了一列花边」。"""
    i0, i1, j0, j1 = extent

    def col_empty(i):
        return all(cells.get((i, j), ".") == "." for j in range(j0, j1 + 1))

    def row_empty(j):
        return all(cells.get((i, j), ".") == "." for i in range(i0, i1 + 1))

    while i1 > i0 and col_empty(i1):
        i1 -= 1
    while i0 < i1 and col_empty(i0):
        i0 += 1
    while j1 > j0 and row_empty(j1):
        j1 -= 1
    while j0 < j1 and row_empty(j0):
        j0 += 1
    return i0, i1, j0, j1


def cells_to_rows(cells, extent):
    i0, i1, j0, j1 = extent
    return ["".join(cells.get((i, j), ".") for i in range(i0, i1 + 1))
            for j in range(j0, j1 + 1)]


# ----------------------------------------------------------------------
# 3. 自检
# ----------------------------------------------------------------------
def symmetry(rows):
    bad = []
    for j, row in enumerate(rows):
        for i in range(len(row) // 2):
            if row[i] != row[len(row) - 1 - i]:
                bad.append((j, i, row[i], row[len(row) - 1 - i]))
    return bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--crop", help="x0,y0,x1,y1 —— 只分析这个矩形")
    ap.add_argument("--out", default="grid.txt")
    ap.add_argument("--plot", help="把定标格点画到原图上，存到这个路径")
    ap.add_argument("--cell", type=float, help="已知格距（像素），跳过搜索")
    ap.add_argument("--cover", type=float, default=0.30, help="判占用的针脚像素占比下限")
    a = ap.parse_args()

    im = Image.open(a.image).convert("RGB")
    arr = np.asarray(im).astype(float)
    ox = oy = 0
    if a.crop:
        x0, y0, x1, y1 = [int(v) for v in a.crop.split(",")]
        arr = arr[y0:y1, x0:x1]
        ox, oy = x0, y0

    ink, info = ink_mask(arr)
    print("布色 %s，前景距离阈值 %.0f，针脚像素占比 %.1f%%"
          % (np.round(info["fabric"]).astype(int), info["dist_thr"],
             ink.mean() * 100))

    pts = feature_points(ink)
    if len(pts) < 12:
        raise SystemExit("特征点太少（%d），先检查 --crop 是否框住了图案" % len(pts))

    if a.cell:
        cell, fit = a.cell, fit_affine(pts, a.cell)
    else:
        cell, fit, _, _ = search_cell(pts)

    d = describe(fit)
    print("特征点 %d，参与拟合 %d，残差中位 %.3f px"
          % (d["n_pts"], d["inliers"], d["median_resid"]))
    print("格距 %.3f × %.3f px（搜索值 %.2f）  旋转 %.3f°  正交偏差 %.3f°"
          % (d["cell_w"], d["cell_h"], cell, d["rot"], d["skew"]))
    print("origin(裁剪坐标系) = (%.2f, %.2f)" % tuple(fit["o"]))
    print("v1 = (%.4f, %.4f)   v2 = (%.4f, %.4f)" % (*fit["v1"], *fit["v2"]))
    if d["inliers"] < 0.5 * d["n_pts"]:
        print("⚠ 内点比例 %d/%d 偏低：可能只框住了半幅、或有透视"
              % (d["inliers"], d["n_pts"]))

    ext = grid_extent(fit)
    cells, stats = classify_cells(arr, ink, fit["o"], fit["v1"], fit["v2"], ext,
                                  cover_thr=a.cover)
    ext = trim_empty_border(cells, ext)
    cells = {k: v for k, v in cells.items()
             if ext[0] <= k[0] <= ext[1] and ext[2] <= k[1] <= ext[3]}
    rows = cells_to_rows(cells, ext)

    occ = [v for k, v in stats.items() if cells.get(k, ".") != "."]
    emp = [v for k, v in stats.items() if cells.get(k, ".") == "."]
    if occ and emp:
        print("占用格针脚占比 min %.2f ｜ 空格 max %.2f  → %s"
              % (min(occ), max(emp), "可分" if min(occ) > max(emp) else "有重叠"))

    print("网格 %d 列 × %d 行（%s）" % (ext[1] - ext[0] + 1, ext[3] - ext[2] + 1, NOTE))
    print()
    for j, row in enumerate(rows):
        print("%2d %s" % (j, row))

    counts = {}
    for ch in "".join(rows):
        if ch != ".":
            counts[ch] = counts.get(ch, 0) + 1
    print()
    print("针脚数 %s  合计 %d" % (counts, sum(counts.values())))

    bad = symmetry(rows)
    if bad:
        print("镜像不对称 %d 处：%s%s"
              % (len(bad), bad[:8], " …" if len(bad) > 8 else ""))
    else:
        print("镜像全对称")

    with open(a.out, "w") as f:
        f.write("\n".join(rows) + "\n")
    print("已写出 %s" % a.out)

    if a.plot:
        from PIL import ImageDraw
        vis = im.copy()
        dr = ImageDraw.Draw(vis)
        for j in range(ext[2], ext[3] + 1):
            for i in range(ext[0], ext[1] + 1):
                x, y = fit["o"] + i * fit["v1"] + j * fit["v2"]
                dr.ellipse([x + ox - 1.6, y + oy - 1.6,
                            x + ox + 1.6, y + oy + 1.6], fill=(0, 255, 128))
        vis.save(a.plot)
        print("定标可视化 %s（绿点应当正好落在每个针脚中心）" % a.plot)


if __name__ == "__main__":
    sys.exit(main())
