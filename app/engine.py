"""展板双面挂条限深规划核心（纯函数，不依赖 Flask / 数据库）。

坐标与几何约定
--------------
* 尺寸单位全部为毫米(mm)。
* 每一面的孔心都从「该面朝向观察者时所见的左上角」量起：x 向右、y 向下。
* 板沿竖直边翻面（绕竖直轴翻转 180°，上下方向不变）。因此背面量得的
  孔心 ``(xb, yb)`` 映射到正面基准坐标系为 ``(W - xb, yb)``。
* 同面任意两孔的孔口圆盘不得相交；正反面孔口投影相交时，重叠区余厚为
  ``T - d_front - d_back``，其余孔下余厚为 ``T - d``。
"""

from __future__ import annotations

import math
from itertools import combinations
from typing import Any

# ---------------------------------------------------------------------------
# 常量（工艺默认值，全部以 mm 为单位；可在 UI 说明中看到规则）
# ---------------------------------------------------------------------------
MAX_STRIPS = 16                 # 最多 16 根挂条
HOLES_PER_STRIP = 2             # 每根挂条同一面两个固定孔
EPS = 1e-6                      # 几何容差
POSITIVE_TOL = 1e-9             # 余厚为正的判定容差
ROUND_STEP = 0.5                # 孔深按 0.5 mm 取整（木工量具刻度）
MIN_ENGAGE_MM = 10.0            # 固定孔最小有效钻入深度下限
ENGAGE_FACTOR = 1.5             # 标准钻入深度 ≈ 1.5 × 孔径
DEEP_EXTRA_MM = 6.0             # 加深搭配相对标准搭配的增量
MIN_WEB_MM = 1.0                # 加深档自身孔底至少保留的余厚

FACE_CN = {"front": "正面", "back": "背面"}
FACE_CODE = {"front": "F", "back": "B"}


class ValidationError(ValueError):
    """录入数据不满足几何 / 业务约束。``errors`` 收集全部中文错误。"""

    def __init__(self, errors: list[str]):
        self.errors = [str(e) for e in errors]
        super().__init__("；".join(self.errors))


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def round_half_up(value: float, step: float = ROUND_STEP) -> float:
    """按 step 向上取到最近刻度（0.5 mm），避免银行家舍入。"""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return 0.0
    n = math.floor(float(value) / step + 0.5)
    return round(n * step, 6)


def as_number(value: Any, label: str, errors: list[str], *,
              positive: bool = True, max_value: float | None = None) -> float | None:
    """把输入安全转成有限数值；失败时把中文错误追加到 errors。"""
    if value is None or value == "":
        errors.append(f"{label}不能为空")
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        errors.append(f"{label}必须是数字（毫米），当前为 {value!r}")
        return None
    if not math.isfinite(num):
        errors.append(f"{label}必须是有限数字")
        return None
    if positive and num <= 0:
        errors.append(f"{label}必须大于 0，当前为 {num:g}")
        return None
    if max_value is not None and num > max_value:
        errors.append(f"{label}过大（上限 {max_value:g} mm）")
        return None
    return num


def face_cn(face: str) -> str:
    return FACE_CN.get(face, str(face))


def hole_key(h: dict[str, Any]) -> str:
    """孔的稳定标识：优先数据库 id，否则用调用方给的 key。"""
    if h.get("id") is not None:
        return f"h{h['id']}"
    if h.get("key") is not None:
        return str(h["key"])
    return f"x{id(h)}"


def strip_label(strip: dict[str, Any], index: int) -> str:
    return str(strip.get("label") or f"挂条{strip.get('seq') or index + 1}")


def hole_label(hv: dict[str, Any]) -> str:
    return f"{hv['strip_label']}·{face_cn(hv['face'])}孔{hv['seq']}"


# ---------------------------------------------------------------------------
# 录入校验
# ---------------------------------------------------------------------------
def validate_board_payload(data: dict[str, Any]) -> list[str]:
    """校验展板参数与全部挂条 / 孔位，返回中文错误列表（空列表 = 通过）。

    一次性收集所有错误，方便网页一次性展示。
    """
    errors: list[str] = []
    width = as_number(data.get("width_mm"), "板宽（宽）", errors, max_value=100000)
    height = as_number(data.get("height_mm"), "板高（高）", errors, max_value=100000)
    thickness = as_number(data.get("thickness_mm"), "板厚", errors, max_value=100000)

    raw_strips = data.get("strips")
    if raw_strips is None:
        raw_strips = []
    if not isinstance(raw_strips, list):
        return ["挂条数据格式错误：strips 必须是数组"]

    if len(raw_strips) > MAX_STRIPS:
        errors.append(f"挂条最多 {MAX_STRIPS} 根，当前录入 {len(raw_strips)} 根")

    # 每个面收集圆盘，用于同面重叠检查
    face_disks: dict[str, list[dict[str, Any]]] = {"front": [], "back": []}

    for si, strip in enumerate(raw_strips):
        if not isinstance(strip, dict):
            errors.append(f"第 {si + 1} 根挂条数据格式错误")
            continue
        sname = strip_label(strip, si)
        face = strip.get("face")
        if face not in FACE_CN:
            errors.append(f"{sname}：面别必须是 front（正面）或 back（背面）")
            face = None

        holes = strip.get("holes")
        if not isinstance(holes, list):
            errors.append(f"{sname}：必须包含两个固定孔")
            continue
        if len(holes) != HOLES_PER_STRIP:
            errors.append(
                f"{sname}（{face_cn(face) if face else '未指定面'}）必须恰好有 "
                f"{HOLES_PER_STRIP} 个固定孔，当前 {len(holes)} 个"
            )

        for hi, hole in enumerate(holes):
            if not isinstance(hole, dict):
                errors.append(f"{sname} 第 {hi + 1} 个孔数据格式错误")
                continue
            label = f"{sname}·{face_cn(face) if face else '?'}孔{hi + 1}"
            x = as_number(hole.get("x_mm"), f"{label} 的孔心 X（距所见左上角）", errors)
            y = as_number(hole.get("y_mm"), f"{label} 的孔心 Y（距所见左上角）", errors)
            dia = as_number(hole.get("diameter_mm"), f"{label} 的孔径", errors,
                            max_value=100000)
            if x is None or y is None or dia is None:
                continue

            r = dia / 2.0
            # 孔口圆盘必须完整位于板内（允许与板边相切）
            if width is not None:
                if x - r < -EPS:
                    errors.append(
                        f"{label} 超出板左缘：X={x:g}，半径={r:g}，"
                        f"左缘余量 {x - r:g} mm（需 ≥ 0）"
                    )
                if x + r > width + EPS:
                    errors.append(
                        f"{label} 超出板右缘：X={x:g}，半径={r:g}，"
                        f"右缘余量 {width - (x + r):g} mm（需 ≥ 0）"
                    )
            if height is not None:
                if y - r < -EPS:
                    errors.append(
                        f"{label} 超出板上缘：Y={y:g}，半径={r:g}，"
                        f"上缘余量 {y - r:g} mm（需 ≥ 0）"
                    )
                if y + r > height + EPS:
                    errors.append(
                        f"{label} 超出板下缘：Y={y:g}，半径={r:g}，"
                        f"下缘余量 {height - (y + r):g} mm（需 ≥ 0）"
                    )

            if face is not None:
                face_disks[face].append({
                    "label": label, "x": x, "y": y, "r": r,
                })

    # 同面任意两孔不得重叠（不同挂条之间也要检查）
    for face, disks in face_disks.items():
        for a, b in combinations(disks, 2):
            dist = math.hypot(a["x"] - b["x"], a["y"] - b["y"])
            sum_r = a["r"] + b["r"]
            if dist < sum_r - EPS:
                errors.append(
                    f"同面（{face_cn(face)}）孔口互不重叠：{a['label']} 与 {b['label']}，"
                    f"中心距 {dist:.1f} mm 小于两孔半径和 {sum_r:.1f} mm"
                )
    return errors


# ---------------------------------------------------------------------------
# 几何投影与重叠
# ---------------------------------------------------------------------------
def flatten_holes(board: dict[str, Any]) -> list[dict[str, Any]]:
    """把带 strips/holes 的展板字典展平为统一的孔视图列表。"""
    width = float(board["width_mm"])
    out: list[dict[str, Any]] = []
    for si, strip in enumerate(board.get("strips", [])):
        face = strip.get("face")
        s_label = strip_label(strip, si)
        for hi, h in enumerate(strip.get("holes", [])):
            hv = {
                "key": hole_key(h) if h.get("id") is not None or h.get("key") else f"s{si}-h{hi}",
                "hole_id": h.get("id"),
                "strip_id": strip.get("id"),
                "strip_seq": strip.get("seq", si + 1),
                "strip_label": s_label,
                "face": face,
                "seq": h.get("seq", hi + 1),
                "x_mm": float(h["x_mm"]),
                "y_mm": float(h["y_mm"]),
                "diameter_mm": float(h["diameter_mm"]),
                "actual_depth_mm": (
                    float(h["actual_depth_mm"])
                    if h.get("actual_depth_mm") is not None else None
                ),
                "_width": width,
            }
            hv["label"] = hole_label(hv)
            out.append(hv)
    return out


def projected_xy(hv: dict[str, Any], width: float) -> tuple[float, float]:
    """返回孔心在正面基准坐标系中的 (x, y)。背面沿竖边翻面 → 水平镜像。"""
    x, y = hv["x_mm"], hv["y_mm"]
    if hv["face"] == "back":
        x = width - x
    return x, y


def _lens_area(r1: float, r2: float, d: float) -> float:
    """两圆相交透镜面积（含包含 / 相切退化情形）。"""
    if d <= 0:
        return math.pi * min(r1, r2) ** 2
    if d >= r1 + r2:
        return 0.0
    if d <= abs(r1 - r2):
        return math.pi * min(r1, r2) ** 2
    a = (d * d + r1 * r1 - r2 * r2) / (2 * d * r1)
    b = (d * d + r2 * r2 - r1 * r1) / (2 * d * r2)
    a = max(-1.0, min(1.0, a))
    b = max(-1.0, min(1.0, b))
    core = (-d + r1 + r2) * (d + r1 - r2) * (d - r1 + r2) * (d + r1 + r2)
    return r1 * r1 * math.acos(a) + r2 * r2 * math.acos(b) - 0.5 * math.sqrt(max(0.0, core))


def find_overlaps(holes: list[dict[str, Any]], width: float) -> list[dict[str, Any]]:
    """找出所有正反面孔口投影相交（含相切）的孔对。"""
    pairs: list[dict[str, Any]] = []
    proj = {hv["key"]: projected_xy(hv, width) for hv in holes}
    for i in range(len(holes)):
        for j in range(i + 1, len(holes)):
            a, b = holes[i], holes[j]
            if a["face"] == b["face"]:
                continue  # 同面重叠已在录入校验中禁止
            ax, ay = proj[a["key"]]
            bx, by = proj[b["key"]]
            dist = math.hypot(ax - bx, ay - by)
            ra, rb = a["diameter_mm"] / 2.0, b["diameter_mm"] / 2.0
            if dist <= ra + rb + EPS:
                mx, my = (ax + bx) / 2.0, (ay + by) / 2.0
                pairs.append({
                    "key_a": a["key"], "key_b": b["key"],
                    "hole_a": a, "hole_b": b,
                    "dist_mm": dist,
                    "radius_sum_mm": ra + rb,
                    "overlap_area_mm2": _lens_area(ra, rb, dist),
                    "mid_x_mm": mx, "mid_y_mm": my,
                    "label": f"{a['label']} ↔ {b['label']}",
                })
    return pairs


# ---------------------------------------------------------------------------
# 两种钻深搭配的生成
# ---------------------------------------------------------------------------
def required_depth(diameter_mm: float) -> float:
    """工艺上建议的最小钻入深度（0.5 mm 刻度向上取整）。"""
    return round_half_up(max(MIN_ENGAGE_MM, ENGAGE_FACTOR * float(diameter_mm)))


def build_combos(board: dict[str, Any]) -> list[dict[str, Any]]:
    """为每根挂条生成恰好两种可用的钻深搭配。

    搭配 A「稳妥限深」：两孔取标准限深（满足最小钻入；若已回填实测，则
    不浅于实测）——余厚最大化的基础档。
    搭配 B「加深固定」：两孔在标准限深上增加 ``DEEP_EXTRA_MM``，并受
    板厚留底 ``MIN_WEB_MM`` 约束——固定更强的备选档。

    注意：这里只生成候选；整板是否为正余厚、选哪一组，由
    :func:`select_best` 在全局枚举中决定。
    """
    thickness = float(board["thickness_mm"])
    result: list[dict[str, Any]] = []
    for si, strip in enumerate(board.get("strips", [])):
        s_label = strip_label(strip, si)
        hole_infos: list[dict[str, Any]] = []
        std_depths: dict[str, float] = {}
        deep_depths: dict[str, float] = {}
        for hi, h in enumerate(strip.get("holes", [])):
            hv_key = hole_key(h) if h.get("id") is not None or h.get("key") else f"s{si}-h{hi}"
            dia = float(h["diameter_mm"])
            req = required_depth(dia)
            actual = h.get("actual_depth_mm")
            actual_num = float(actual) if actual is not None else None
            # 重排不得选比实测更浅的深度：实测是硬下界
            floor_val = req if actual_num is None else max(req, actual_num)
            std = round_half_up(floor_val)
            deep_raw = min(thickness - MIN_WEB_MM, floor_val + DEEP_EXTRA_MM)
            deep = round_half_up(max(deep_raw, std))
            std_depths[hv_key] = std
            deep_depths[hv_key] = deep
            hole_infos.append({
                "key": hv_key,
                "hole_id": h.get("id"),
                "seq": h.get("seq", hi + 1),
                "x_mm": float(h["x_mm"]),
                "y_mm": float(h["y_mm"]),
                "diameter_mm": dia,
                "actual_depth_mm": actual_num,
                "required_depth_mm": req,
                "std_depth_mm": std,
                "deep_depth_mm": deep,
            })

        result.append({
            "strip_id": strip.get("id"),
            "strip_seq": strip.get("seq", si + 1),
            "label": s_label,
            "face": strip.get("face"),
            "holes": hole_infos,
            "combos": [
                {
                    "index": 0,
                    "code": "A",
                    "name": "搭配 A · 稳妥限深",
                    "strategy": "conservative",
                    "summary": "两孔按标准限深钻孔，满足固定所需最小钻入，余厚最大",
                    "depths": std_depths,
                },
                {
                    "index": 1,
                    "code": "B",
                    "name": "搭配 B · 加深固定",
                    "strategy": "deep",
                    "summary": f"两孔在标准限深上各加深 {DEEP_EXTRA_MM:g} mm，"
                               f"且孔底至少留 {MIN_WEB_MM:g} mm",
                    "depths": deep_depths,
                },
            ],
        })
    return result


# ---------------------------------------------------------------------------
# 余厚评估
# ---------------------------------------------------------------------------
def evaluate_selection(board: dict[str, Any],
                       combos: list[dict[str, Any]],
                       choice: dict[Any, int]) -> dict[str, Any]:
    """按给定选组（{strip_id: combo_index}）计算各临界点余厚。

    返回报告包含：每个孔底的单孔余厚、每对正反投影重叠区的双孔余厚、
    全局最薄余厚、是否全部为正、按余厚升序的临界点列表。
    """
    thickness = float(board["thickness_mm"])
    width = float(board["width_mm"])
    holes = flatten_holes(board)
    hole_by_key = {hv["key"]: hv for hv in holes}

    # 汇总本次选组下每个孔的限深
    depths: dict[str, float] = {}
    chosen_meta: list[dict[str, Any]] = []
    for sc in combos:
        sid = sc["strip_id"]
        idx = int(choice.get(str(sid), choice.get(sid, 0)))
        idx = max(0, min(1, idx))
        combo = sc["combos"][idx]
        for k, d in combo["depths"].items():
            depths[k] = float(d)
        chosen_meta.append({
            "strip_id": sid, "label": sc.get("label", ""), "face": sc.get("face"),
            "combo_index": idx,
            "combo_code": combo.get("code", "AB"[idx]),
            "combo_name": combo.get("name", ""),
        })

    points: list[dict[str, Any]] = []

    # 1) 每个孔自身孔底：板厚 - 单孔深度（“其余孔下只减一孔”）
    for hv in holes:
        d = depths.get(hv["key"])
        if d is None:
            continue
        residual = thickness - d
        points.append({
            "kind": "single",
            "kind_cn": "孔底 · 单孔覆盖",
            "key": hv["key"],
            "label": hv["label"],
            "face": hv["face"],
            "x_mm": hv["x_mm"],
            "y_mm": hv["y_mm"],
            "depth_mm": round(d, 3),
            "residual_raw_mm": residual,
            "residual_mm": round(residual, 3),
            "formula": f"T({thickness:g}) − d({d:g}) = {residual:g}",
        })

    # 2) 正反投影重叠区：板厚 - 两孔深度
    overlaps = find_overlaps(holes, width)
    for p in overlaps:
        ka, kb = p["key_a"], p["key_b"]
        da, db = depths.get(ka), depths.get(kb)
        if da is None or db is None:
            continue
        residual = thickness - da - db
        points.append({
            "kind": "overlap",
            "kind_cn": "正反孔口投影重叠区",
            "key": f"{ka}||{kb}",
            "label": p["label"],
            "keys": [ka, kb],
            "x_mm": round(p["mid_x_mm"], 2),
            "y_mm": round(p["mid_y_mm"], 2),
            "dist_mm": round(p["dist_mm"], 2),
            "overlap_area_mm2": round(p["overlap_area_mm2"], 1),
            "depth_a_mm": round(da, 3),
            "depth_b_mm": round(db, 3),
            "residual_raw_mm": residual,
            "residual_mm": round(residual, 3),
            "formula": f"T({thickness:g}) − d₁({da:g}) − d₂({db:g}) = {residual:g}",
        })

    if points:
        min_raw = min(p["residual_raw_mm"] for p in points)
        min_residual = round(min_raw, 3)
        thinnest = [p for p in points if abs(p["residual_raw_mm"] - min_raw) <= 1e-9]
    else:
        min_raw, min_residual, thinnest = None, None, []

    feasible = min_raw is not None and min_raw > POSITIVE_TOL
    # 深度本身必须为正
    if any(d <= 0 for d in depths.values()):
        feasible = False

    points_sorted = sorted(points, key=lambda p: p["residual_raw_mm"])
    total_depth = sum(depths.values())

    return {
        "feasible": feasible,
        "min_residual_mm": min_residual,
        "min_residual_raw_mm": min_raw,
        "thinnest_points": [
            {"kind": p["kind"], "kind_cn": p["kind_cn"], "label": p["label"],
             "residual_mm": p["residual_mm"], "formula": p["formula"]}
            for p in thinnest
        ],
        "points": points_sorted,
        "depths": {k: round(v, 3) for k, v in depths.items()},
        "chosen": chosen_meta,
        "overlap_count": len(overlaps),
        "total_depth_mm": round(total_depth, 3),
    }


def select_best(board: dict[str, Any], combos: list[dict[str, Any]]) -> dict[str, Any]:
    """枚举每根挂条的两种选组（最多 2^16 = 65536），选最薄余厚最大的方案。

    目标（按优先级）：
      1. 所有临界点余厚严格为正；
      2. 全局最薄处余厚最大化；
      3. 并列时总钻深更小（更保守）；
      4. 再并列时选位序更小的组合位（确定性，优先搭配 A）。
    """
    n = len(combos)
    if n == 0:
        return {
            "feasible": False,
            "total_assignments": 0,
            "best_choice": {},
            "best_report": None,
            "diagnostics": ["尚未添加挂条，无法生成钻深方案"],
        }

    best_score = None
    best_bits = None
    best_choice: dict[str, int] = {}
    best_report = None

    for bits in range(1 << n):
        choice = {str(sc["strip_id"]): (bits >> i) & 1 for i, sc in enumerate(combos)}
        report = evaluate_selection(board, combos, choice)
        if not report["feasible"]:
            continue
        score = (
            report["min_residual_raw_mm"],   # 最薄余厚越大越好
            -report["total_depth_mm"],       # 并列时总深度越小越好
            -bits,                           # 再并列优先靠前的搭配位
        )
        if best_score is None or score > best_score:
            best_score = score
            best_bits = bits
            best_choice = choice
            best_report = report

    diagnostics: list[str] = []
    if best_report is None:
        # 无解：用“全部搭配 A（每孔最浅）”的报告给出具体原因
        shallow_choice = {str(sc["strip_id"]): 0 for sc in combos}
        base = evaluate_selection(board, combos, shallow_choice)
        for p in base["points"]:
            if p["residual_raw_mm"] <= POSITIVE_TOL:
                if p["kind"] == "overlap":
                    diagnostics.append(
                        f"{p['label']} 投影重叠：即使两孔都取最浅限深，"
                        f"余厚 {p['residual_mm']:g} mm（{p['formula']}），不满足严格为正"
                    )
                else:
                    diagnostics.append(
                        f"{p['label']} 孔深已接近/超过板厚：余厚 {p['residual_mm']:g} mm"
                        f"（{p['formula']}）"
                    )
        if not diagnostics:
            diagnostics.append("所有选组都无法保证余厚为正，请减浅孔深、调整孔位或更换更厚的板")

    return {
        "feasible": best_report is not None,
        "total_assignments": 1 << n,
        "evaluated": 1 << n,
        "best_bits": best_bits,
        "best_choice": best_choice,
        "best_report": best_report,
        "diagnostics": diagnostics,
    }


def plan_board(board: dict[str, Any]) -> dict[str, Any]:
    """完整规划：生成双搭配 → 全局选优 → 组装可持久化的方案结果。"""
    errors = validate_board_payload(board)
    if errors:
        raise ValidationError(errors)
    combos = build_combos(board)
    selection = select_best(board, combos)
    if selection["feasible"]:
        rep = selection["best_report"]
        thinnest = "；".join(
            f"{t['label']}（余厚 {t['residual_mm']:g} mm）"
            for t in rep["thinnest_points"]
        )
        message = (
            f"枚举 {selection['total_assignments']} 种选组后，最优方案最薄处余厚 "
            f"{rep['min_residual_mm']:g} mm（>0）。最薄处：{thinnest}。"
        )
        return {
            "feasible": True,
            "message": message,
            "combos": combos,
            "choice": selection["best_choice"],
            "report": rep,
            "total_assignments": selection["total_assignments"],
            "diagnostics": [],
        }
    return {
        "feasible": False,
        "message": "排不出满足“余厚严格为正”的方案：" + "；".join(selection["diagnostics"]),
        "combos": combos,
        "choice": {},
        "report": None,
        "total_assignments": selection["total_assignments"],
        "diagnostics": selection["diagnostics"],
    }
