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
PLAN_RULE_VERSION = "step-0.5-b-compliant-v2"  # 当前排表规则版本（写入方案快照）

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
def ceil_to_step(value: float, step: float = ROUND_STEP) -> float:
    """向上取到最近的 step 刻度（0.5 mm）。

    与四舍五入不同，12.1 mm 必须取 12.5 mm，绝不能回落到 12.0 mm 而浅于
    实测 / 工艺下限；值本身恰在刻度上时保持不变。用 ``round(..., 9)``
    吸收二进制浮点误差后再取整。
    """
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return 0.0
    n = math.ceil(round(float(value) / step, 9))
    return round(n * step, 6)


def floor_to_step(value: float, step: float = ROUND_STEP) -> float:
    """向下取到最近的 step 刻度（0.5 mm）；用于 B 档最深合规刻度。"""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return 0.0
    n = math.floor(round(float(value) / step, 9))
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
    """工艺上建议的最小钻入深度（最大刻度向上取整到 0.5 mm）。"""
    return ceil_to_step(max(MIN_ENGAGE_MM, ENGAGE_FACTOR * float(diameter_mm)))


def build_combos(board: dict[str, Any]) -> list[dict[str, Any]]:
    """为每根挂条生成 A / B 两种钻深搭配（按 0.5 mm 刻度）。

    * 下界 ``floor = max(工艺下限, 实测深度)``：重排各孔限深不得浅于下界。
    * 搭配 A「稳妥限深」：取**达到下界的最浅 0.5 mm 刻度**
      ``ceil_to_step(floor)``。如实测 12.1 mm，A 取 12.5 mm，绝不回落
      到 12.0 mm。
    * 搭配 B「加深固定」：取**合规的最深 0.5 mm 刻度**，须同时满足
      ① 达到同一下界；② 不超过原加深目标 ``floor + 6 mm``；
      ③ 每孔孔底至少留 ``1 mm`` 板厚（深度 ≤ T − 1）。
      即 ``floor_to_step(min(floor + 6, T − 1))``，且不浅于 A。
    * 每根挂条任一孔不存在合规 B 刻度时，整根挂条的 B 搭配标记为
      ``available = False``（选优、手动预览都不得使用）；A 仍按规则评估。

    注意：这里只生成候选；整板是否为正余厚、选哪一组，由
    :func:`select_best` 在全局枚举中决定。
    """
    thickness = float(board["thickness_mm"])
    result: list[dict[str, Any]] = []
    for si, strip in enumerate(board.get("strips", [])):
        s_label = strip_label(strip, si)
        face = strip.get("face")
        hole_infos: list[dict[str, Any]] = []
        std_depths: dict[str, float] = {}
        deep_depths: dict[str, float] = {}
        deep_failures: list[str] = []
        for hi, h in enumerate(strip.get("holes", [])):
            hv_key = hole_key(h) if h.get("id") is not None or h.get("key") else f"s{si}-h{hi}"
            dia = float(h["diameter_mm"])
            req = required_depth(dia)
            actual = h.get("actual_depth_mm")
            actual_num = float(actual) if actual is not None else None
            # 工艺下限与实测深度的较深者是不可突破的下界
            floor_val = req if actual_num is None else max(req, actual_num)

            # A：达到下界的最浅刻度（向上取整）
            std = ceil_to_step(floor_val)

            # B：合规的最深刻度（向下取整）
            target = round(floor_val + DEEP_EXTRA_MM, 9)   # 原加深目标
            max_by_web = round(thickness - MIN_WEB_MM, 9)  # 留 1 mm 板厚
            deep = floor_to_step(min(target, max_by_web))
            deep_ok = deep >= std - 1e-9 and deep > 0
            if deep_ok:
                deep_depths[hv_key] = deep
            else:
                hole_cn = f"孔{hi + 1}"
                if max_by_web + 1e-9 < floor_val:
                    reason = (
                        f"{hole_cn}：板厚 {thickness:g} mm 留 {MIN_WEB_MM:g} mm 后最深 "
                        f"{max_by_web:g} mm，达不到下限 {floor_val:g} mm"
                    )
                else:
                    reason = (
                        f"{hole_cn}：合规最深刻度 {deep:g} mm 达不到下限 {floor_val:g} mm"
                        f"（A 需 {std:g} mm）"
                    )
                deep_failures.append(reason)
            std_depths[hv_key] = std
            hole_infos.append({
                "key": hv_key,
                "hole_id": h.get("id"),
                "seq": h.get("seq", hi + 1),
                "x_mm": float(h["x_mm"]),
                "y_mm": float(h["y_mm"]),
                "diameter_mm": dia,
                "actual_depth_mm": actual_num,
                "required_depth_mm": req,
                "depth_floor_mm": round(floor_val, 3),
                "std_depth_mm": std,
                "deep_target_mm": round(target, 3),
                "deep_depth_mm": deep if deep_ok else None,
                "deep_available": deep_ok,
            })

        b_available = not deep_failures
        b_reason = ""
        if not b_available:
            b_reason = (
                f"{s_label} 的搭配 B 不可用：" + "；".join(deep_failures) +
                f"。需达到下界且每孔至少留 {MIN_WEB_MM:g} mm 板厚。"
            )

        result.append({
            "strip_id": strip.get("id"),
            "strip_seq": strip.get("seq", si + 1),
            "label": s_label,
            "face": face,
            "holes": hole_infos,
            "combos": [
                {
                    "index": 0,
                    "code": "A",
                    "name": "搭配 A · 稳妥限深",
                    "strategy": "conservative",
                    "available": True,
                    "summary": "两孔取达到工艺下限与实测深度的最浅 0.5 mm 刻度，余厚最大",
                    "depths": std_depths,
                    "unavailable_reason": "",
                },
                {
                    "index": 1,
                    "code": "B",
                    "name": "搭配 B · 加深固定",
                    "strategy": "deep",
                    "available": b_available,
                    "summary": (
                        f"两孔取合规的最深 0.5 mm 刻度：达到同一下限、"
                        f"不超过原加深目标（+{DEEP_EXTRA_MM:g} mm）、"
                        f"每孔至少留 {MIN_WEB_MM:g} mm 板厚"
                    ),
                    "depths": deep_depths,
                    "unavailable_reason": b_reason,
                },
            ],
        })
    return result


def unavailable_b_strips(combos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """返回 B 搭配不可用的挂条摘要（label / 原因），供接口与页面提示。"""
    out: list[dict[str, Any]] = []
    for sc in combos:
        b = next((c for c in sc.get("combos", []) if c.get("index") == 1), None)
        if b is not None and not b.get("available", True):
            out.append({
                "strip_id": sc.get("strip_id"),
                "label": sc.get("label", ""),
                "reason": b.get("unavailable_reason", ""),
            })
    return out


def combo_available(sc: dict[str, Any], idx: int) -> bool:
    """挂条 ``sc`` 的第 ``idx`` 种搭配是否可用（旧快照缺字段时按可用）。"""
    for c in sc.get("combos", []):
        if int(c.get("index", -1)) == int(idx):
            return bool(c.get("available", True))
    return False


def hole_cn_from_info(info: dict[str, Any]) -> str:
    return f"孔{info.get('seq', '?')}"


def describe_combo_rule(idx: int) -> str:
    """返回某搭配（0=A / 1=B）的现行排表规则摘要，供旧表复核提示。"""
    if idx == 0:
        return ("A 档须取达到工艺下限与实测深度的最浅 0.5 mm 刻度，"
                "不得浅于下界")
    return (f"B 档须为合规的最深 0.5 mm 刻度：达到同一下限、不超过原加深目标"
            f"（下限 +{DEEP_EXTRA_MM:g} mm）、每孔至少留 {MIN_WEB_MM:g} mm 板厚；"
            f"任一项不满足则整组 B 不可用")


def check_plan_compliance(board: dict[str, Any],
                          plan: dict[str, Any] | None) -> dict[str, Any]:
    """按现行 0.5 mm 刻度与 B 档规则复核一张已落库的方案表。

    用于打开旧板时识别「旧规则生成的违规档位」：A 必须是达到下界的最浅
    刻度；B 必须可用时才存在，且取合规最深刻度（达到下界、不超过原加深
    目标、每孔至少留 1 mm 板厚）。

    返回 ``{checked, compliant, needs_replan, violations}``；历史快照缺少
    新字段不作为违规，一切以当前孔位 / 实测数据重新推算的刻度为准。
    """
    if not plan:
        return {"checked": False, "compliant": True, "needs_replan": False,
                "violations": [], "rules": [describe_combo_rule(0), describe_combo_rule(1)]}

    fresh = build_combos(board)
    saved = plan.get("combos") or []
    saved_by_id = {str(sc.get("strip_id")): sc for sc in saved}
    choice = {str(k): int(v) for k, v in (plan.get("choice") or {}).items()}
    thickness = float(board["thickness_mm"])
    violations: list[str] = []

    for sc in fresh:
        label = sc.get("label", "")
        sid = str(sc.get("strip_id"))
        saved_sc = saved_by_id.get(sid)
        if saved_sc is None:
            violations.append(f"{label}：旧表缺少该挂条的深度档位")
            continue
        saved_combos = {int(c.get("index", -1)): c for c in saved_sc.get("combos", [])}
        b_available = combo_available(sc, 1)

        for info in sc["holes"]:
            key = info["key"]
            floor = info["depth_floor_mm"]
            want_a = info["std_depth_mm"]
            want_b = info["deep_depth_mm"]

            saved_a = (saved_combos.get(0, {}).get("depths") or {}).get(key)
            if saved_a is None:
                violations.append(f"{label} {hole_cn_from_info(info)}：旧表缺少 A 档深度")
            else:
                saved_a = float(saved_a)
                if saved_a + EPS < floor:
                    violations.append(
                        f"{label} {hole_cn_from_info(info)}：A 档 {saved_a:g} mm 浅于下界 "
                        f"{floor:g} mm（需 ≥ 下界）"
                    )
                elif abs(saved_a - want_a) > EPS:
                    violations.append(
                        f"{label} {hole_cn_from_info(info)}：A 档 {saved_a:g} mm 不是达到下界的"
                        f"最浅 0.5 mm 刻度（应为 {want_a:g} mm）"
                    )

            saved_b = (saved_combos.get(1, {}).get("depths") or {}).get(key)
            if not b_available:
                if saved_b is not None:
                    violations.append(
                        f"{label} {hole_cn_from_info(info)}：B 档无合规刻度（须达到下界、"
                        f"不超过原加深目标、留足板厚），旧表仍列出 {float(saved_b):g} mm"
                    )
                if choice.get(sid) == 1:
                    violations.append(f"{label}：B 档不可用，旧表仍选用 B 档")
                continue
            if saved_b is None:
                violations.append(f"{label} {hole_cn_from_info(info)}：旧表缺少 B 档深度")
                continue
            saved_b = float(saved_b)
            target = info["deep_target_mm"]
            web = thickness - MIN_WEB_MM
            if saved_b + EPS < floor:
                violations.append(
                    f"{label} {hole_cn_from_info(info)}：B 档 {saved_b:g} mm 未达到下限 "
                    f"{floor:g} mm"
                )
            elif saved_b > target + EPS:
                violations.append(
                    f"{label} {hole_cn_from_info(info)}：B 档 {saved_b:g} mm 超过原加深目标 "
                    f"{target:g} mm"
                )
            elif saved_b > web + EPS:
                violations.append(
                    f"{label} {hole_cn_from_info(info)}：B 档 {saved_b:g} mm 使孔底剩余板厚"
                    f"不足 {MIN_WEB_MM:g} mm（须 ≤ {web:g} mm）"
                )
            elif abs(saved_b - want_b) > EPS:
                violations.append(
                    f"{label} {hole_cn_from_info(info)}：B 档 {saved_b:g} mm 不是合规最深 "
                    f"0.5 mm 刻度（应为 {want_b:g} mm）"
                )

    return {
        "checked": True,
        "compliant": not violations,
        "needs_replan": bool(violations),
        "violations": violations,
        "rules": [describe_combo_rule(0), describe_combo_rule(1)],
    }


def hole_cn_from_info(info: dict[str, Any]) -> str:
    return f"孔{info.get('seq', '?')}"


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

    # 汇总本次选组下每个孔的限深；B 不可用的挂条不得被选中
    depths: dict[str, float] = {}
    chosen_meta: list[dict[str, Any]] = []
    invalid_choices: list[str] = []
    for sc in combos:
        sid = sc["strip_id"]
        idx = int(choice.get(str(sid), choice.get(sid, 0)))
        idx = max(0, min(1, idx))
        if not combo_available(sc, idx):
            invalid_choices.append(
                f"{sc.get('label', sid)} 的搭配 {'AB'[idx]} 不可用"
            )
            idx = 0  # 仅为生成可读报告，回落到 A；整份报告仍判不可行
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
    # 选用了不可用的搭配（B 无合规刻度）同样判为不可行
    if invalid_choices:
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
        "invalid_choices": invalid_choices,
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
    b_blocked = unavailable_b_strips(combos)
    b_notes = [s["reason"] for s in b_blocked]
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
        if b_notes:
            message += "注意：" + "；".join(b_notes)
        return {
            "feasible": True,
            "message": message,
            "combos": combos,
            "choice": selection["best_choice"],
            "report": rep,
            "total_assignments": selection["total_assignments"],
            "diagnostics": [],
            "unavailable_b_strips": b_blocked,
        }
    diags = list(selection["diagnostics"])
    if b_notes:
        diags = b_notes + diags
    return {
        "feasible": False,
        "message": "排不出满足“余厚严格为正”的方案：" + "；".join(diags),
        "combos": combos,
        "choice": {},
        "report": None,
        "total_assignments": selection["total_assignments"],
        "diagnostics": diags,
        "unavailable_b_strips": b_blocked,
    }
