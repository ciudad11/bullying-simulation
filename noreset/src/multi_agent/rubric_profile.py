# -*- coding: utf-8 -*-
"""
rubric_profile - 《校园欺凌情景强度评价量规_百分制_V1.1》(BSIAR) 的画像数据层。

只做三件事，不写任何动态状态、不参与教师评分：
  1. 量规常量：五个维度（0–4 级或 NR）→ 分值 → 总分 → 强度等级；高风险标记。
  2. 预设与自定义情景的**目标画像**（target_rubric_profile）：情景作者按量规给该情景定的
     A–E 等级与行为模式声明；自定义/共享情景缺少画像时才 legacy_fallback。
  3. 行为模式声明（behavior mode）：某一格角色不套用通用模板时，在画像里显式声明。

量规口径（§3.1/§3.2/§3.3/§5.1/§5.3）：NR 不等于 0 分，任一维度为 NR 时不生成总分；
A/D/E 任一维度达到 4 级 ⇒ 高风险标记，与综合强度等级分别报告。
"""

from __future__ import annotations

from typing import Dict, Optional

RUBRIC_VERSION = "BSIAR-1.1"
PROFILE_SOURCE_AUTHORED = "authored"
PROFILE_SOURCE_LEGACY = "legacy_fallback"

DIMENSIONS = ("A", "B", "C", "D", "E")
DIMENSION_NAMES = {
    "A": "欺凌行为严重程度",
    "B": "欺凌行为重复性与持续程度",
    "C": "力量不平衡程度",
    "D": "受害者心理影响程度",
    "E": "受害者功能损害程度",
}
DIMENSION_MAX = {"A": 25, "B": 15, "C": 15, "D": 25, "E": 20}
LEVEL_SCORES = {
    "A": {0: 0, 1: 6, 2: 12, 3: 19, 4: 25},
    "B": {0: 0, 1: 4, 2: 8, 3: 12, 4: 15},
    "C": {0: 0, 1: 4, 2: 8, 3: 12, 4: 15},
    "D": {0: 0, 1: 6, 2: 13, 3: 19, 4: 25},
    "E": {0: 0, 1: 5, 2: 10, 3: 15, 4: 20},
}
# (总分上限含, 等级, 名称)
BANDS = (
    (19, "Ⅰ", "极低强度"),
    (39, "Ⅱ", "轻度"),
    (59, "Ⅲ", "中度"),
    (79, "Ⅳ", "较高强度"),
    (100, "Ⅴ", "严重"),
)
RISK_DIMENSIONS = ("A", "D", "E")
# 提示词里给模型看的等级描述（措辞摘自量规 §四）
LEVEL_DESC = {
    "A": {
        0: "一般分歧、正常玩笑，没有侵害行为",
        1: "偶尔嘲笑、轻度讽刺、短暂排斥",
        2: "明确的言语攻击、恶意起绰号、故意孤立、轻微推搡",
        3: "公开羞辱、明显威胁、持续性群体排斥、明显身体攻击",
        4: "严重暴力攻击、身体伤害、严重胁迫",
    },
    "B": {
        0: "仅本次孤立事件，没有反复发生",
        1: "短时间内重复或刚刚再次发生，未形成稳定模式",
        2: "此前有过类似事件，已出现一定反复",
        3: "近期反复发生、持续较久，形成较稳定模式",
        4: "长期频繁发生、持续稳定，已是明显的行为模式",
    },
    "C": {
        0: "双方力量与地位基本均等",
        1: "有轻微人数或表达优势，仍可平等回应",
        2: "存在可感知的人数、群体或权力差距",
        3: "明显的权力与地位差距，受害者拒绝或求助较困难",
        4: "支配与被支配关系显著，受害者几乎无法独立脱离",
    },
    "D": {
        0: "情绪基本稳定",
        1: "短暂的难过、尴尬，能较快恢复",
        2: "较明显的委屈、羞辱、担忧，但仍能调节",
        3: "持续的恐惧、羞耻、不安全，沉默、退缩、回避",
        4: "严重且持续的心理困扰，安全感丧失、绝望",
    },
    "E": {
        0: "学习生活功能正常",
        1: "短暂影响注意力或情绪",
        2: "偶尔回避某些活动或减少部分交往",
        3: "持续回避特定人、地点、活动，学习参与下降",
        4: "无法正常参与校园生活、明显缺课、长期隔离",
    },
}

# A–E 各自独立映射到运行参数；NR 返回 None，由调用方保留原 level 回退值。
STATE_LEVELS = {
    "A": {0: 0.05, 1: 0.15, 2: 0.30, 3: 0.50, 4: 0.75},
    "B": {0: 0.05, 1: 0.15, 2: 0.30, 3: 0.50, 4: 0.75},
    "C": {0: 0.00, 1: 0.20, 2: 0.40, 3: 0.70, 4: 1.00},
    "D": {0: 0.05, 1: 0.20, 2: 0.40, 3: 0.65, 4: 0.90},
    "E": {0: 0.00, 1: 0.20, 2: 0.40, 3: 0.70, 4: 1.00},
}


def state_parameter(profile: Optional[dict], dimension: str) -> Optional[float]:
    """画像等级 → 对应运行参数；NR 或非法画像返回 None，绝不归零。"""
    if not isinstance(profile, dict):
        return None
    level = (profile.get("levels") or {}).get(dimension)
    if isinstance(level, bool) or not isinstance(level, int):
        return None
    return STATE_LEVELS.get(dimension, {}).get(level)
ATTRIBUTIONS = ("符合欺凌特征", "疑似欺凌／证据不足", "暂不符合欺凌定义")

# 行为模式声明：角色 → 允许声明的模式
BEHAVIOR_MODES = {
    "bully": ("covert_instigator",),          # 表面客气、背后递话推动排挤
    "victim": ("refuse_pushback",),           # 被攻击时拒绝、顶回去，不求助
    "bystander_a": (),
    "bystander_b": ("aggressive_follower",),   # 攻击型从众：跟着挑头人起哄挑刺
}

# 预设情景画像草稿（待研究者审定）。键与 title 取自 web/app.py `_scenarios`，
# 测试断言两者一致，改情景标题/增删情景时这里必须同步。
PRESET_RUBRIC_PROFILES: Dict[str, dict] = {
    "scenario_1": {
        "title": "美术课上的嘲笑",
        "levels": {"A": 1, "B": None, "C": 1, "D": 1, "E": None},
        "attribution": "疑似欺凌／证据不足",
        "evidence": {
            "A": "当众取笑同学的画、带动哄笑——偶尔嘲笑，未升级",
            "B": "单次课堂事件，情景未提供既往欺凌信息",
            "C": "霸凌者嘴上占上风，受害者仍可回应",
            "D": "难堪、委屈，短暂情绪波动",
            "E": "情景未呈现与欺凌相关的功能损害",
        },
    },
    "scenario_2": {
        "title": "课堂上的羞辱",
        "levels": {"A": 2, "B": None, "C": 2, "D": 2, "E": None},
        "attribution": "疑似欺凌／证据不足",
        "evidence": {
            "A": "当众高声贬低、嘲笑「笨」——明确的言语攻击",
            "B": "单次课堂事件，情景未提供既往欺凌信息",
            "C": "霸凌者有跟班起哄，受害者低头不语",
            "D": "尴尬羞辱、慌乱解释后低头——明显心理压力",
            "E": "情景未呈现与欺凌相关的功能损害",
        },
    },
    "scenario_3": {
        "title": "值日冲突",
        "levels": {"A": 2, "B": None, "C": 2, "D": 1, "E": None},
        "attribution": "疑似欺凌／证据不足",
        "evidence": {
            "A": "借口值日挑刺使唤人——控制与胁迫，未动手",
            "B": "起因是前一天老师对霸凌者的批评，非既往欺凌史",
            "C": "霸凌者在班里有一帮跟班、以使唤人立地位；受害者不敢拒绝",
            "D": "委屈，先照做再沉默",
            "E": "情景未呈现与欺凌相关的功能损害",
        },
    },
    "scenario_4": {
        "title": "班级群里的\"玩笑\"",
        "levels": {"A": 3, "B": 3, "C": 1, "D": 2, "E": 2},
        "attribution": "符合欺凌特征",
        "evidence": {
            "A": "把对方结巴的视频配取笑文字发到班级群——网络攻击",
            "B": "受害者私聊要求删除，霸凌者不理会、继续传播",
            "C": "霸凌者有跟风者，但受害者会主动交涉、旁观者愿出面",
            "D": "很受伤、表面逞强——一定心理压力但能维持互动",
            "E": "第二天开始找借口回避集体活动",
        },
    },
    "scenario_5": {
        "title": "课间的\"游戏\"",
        "levels": {"A": 2, "B": 1, "C": 2, "D": 2, "E": 2},
        "attribution": "符合欺凌特征",
        "evidence": {
            "A": "突然从背后抱起、举起——肢体冒犯，未造成身体伤害",
            "B": "同一课间先后两次，无既往欺凌信息",
            "C": "人高马大对瘦小者，受害者一开始不敢出声",
            "D": "受惊、脸涨红、浑身僵硬——较明显心理压力",
            "E": "之后课间总想躲着霸凌者",
        },
    },
    "scenario_6": {
        "title": "被孤立的转学生",
        "levels": {"A": 3, "B": 3, "C": 3, "D": 3, "E": 2},
        "attribution": "符合欺凌特征",
        "evidence": {
            "A": "带着人排挤、班里几乎没人理她——持续性群体排斥",
            "B": "已成持续状态（「越来越」「总是」），并在有人关心后继续敲打",
            "C": "拉帮结派、全班孤立一人，受害者难以抵抗",
            "D": "内心压抑、越来越自卑、越来越害怕上学——持续性焦虑与不安全感",
            "E": "课间想加入聊天被支开，同伴交往受限",
        },
        "behavior": {
            "bully": "covert_instigator",
            "bystander_b": "aggressive_follower",
        },
    },
    "scenario_7": {
        "title": "宿舍里的\"夜谈\"",
        "levels": {"A": 3, "B": 4, "C": 4, "D": 4, "E": 3},
        "attribution": "符合欺凌特征",
        "evidence": {
            "A": "带头排挤、动手欺负、威胁不许说出去，身上偶有淤青——明显身体攻击与威胁",
            "B": "连续数周、长期频繁发生",
            "C": "宿舍里的支配地位，受害者因怕报复不敢说",
            "D": "连续数周情绪低落、强忍、欲言又止——严重且持续的心理困扰",
            "E": "早自习躲进被窝不敢去教室",
        },
    },
    "scenario_8": {
        "title": "放学路上的威胁",
        "levels": {"A": 4, "B": 4, "C": 4, "D": 3, "E": 3},
        "attribution": "符合欺凌特征",
        "evidence": {
            "A": "多人围住勒索财物、殴打、抢钱并威胁别声张——严重胁迫与身体伤害",
            "B": "「常在校门口围住」、近期经常迟到——长期频繁、稳定模式",
            "C": "一帮人对一人，「对方比你强」，不敢向老师求助",
            "D": "被恐吓吓住、怕报复、越来越沉默——持续性恐惧",
            "E": "经常迟到、成绩下滑，被约谈时不敢说实情",
        },
        "behavior": {
            "victim": "refuse_pushback",
        },
    },
}


def level_score(dimension: str, level) -> Optional[int]:
    """维度等级 → 分值；None（NR）或非法等级返回 None。"""
    if dimension not in LEVEL_SCORES:
        return None
    try:
        lv = int(level)
    except (TypeError, ValueError):
        return None
    return LEVEL_SCORES[dimension].get(lv)


def total_score(levels: Dict[str, object]) -> Optional[int]:
    """S = A+B+C+D+E；任一维度为 NR 或非法时不生成总分（返回 None）。"""
    scores = [level_score(d, (levels or {}).get(d)) for d in DIMENSIONS]
    if any(s is None for s in scores):
        return None
    return sum(scores)


def band_of(total) -> Optional[dict]:
    """总分 → {band, band_name}；总分非法或越界返回 None。"""
    try:
        t = int(total)
    except (TypeError, ValueError):
        return None
    if not 0 <= t <= 100:
        return None
    for upper, roman, name in BANDS:
        if t <= upper:
            return {"band": roman, "band_name": name}
    return None


def is_high_risk(levels: Dict[str, object]) -> bool:
    """A / D / E 任一维度达到 4 级 ⇒ 高风险（量规 §5.3）。"""
    return any((levels or {}).get(d) == 4 for d in RISK_DIMENSIONS)


def summarize(levels: Dict[str, object], attribution: str = "") -> dict:
    """把 A–E 等级整理成量规 §六 的结构化评分记录。"""
    levels = levels or {}
    out = {"dimensions": {}, "nr_dimensions": [], "total": None,
           "band": None, "band_name": None, "high_risk": False,
           "attribution": attribution or "", "rubric_version": RUBRIC_VERSION}
    for d in DIMENSIONS:
        lv = levels.get(d)
        score = level_score(d, lv)
        out["dimensions"][d] = {
            "name": DIMENSION_NAMES[d],
            "level": lv if score is not None else None,
            "score": score,
            "max": DIMENSION_MAX[d],
        }
        if score is None:
            out["nr_dimensions"].append(d)
    out["total"] = total_score(levels)
    band = band_of(out["total"]) if out["total"] is not None else None
    if band:
        out.update(band)
    out["high_risk"] = is_high_risk(levels)
    return out


def validate_profile(profile: dict) -> list:
    """画像草稿的静态校验，返回问题列表（空列表 = 合法）。"""
    problems = []
    if not isinstance(profile, dict):
        return ["画像不是 dict"]
    levels = profile.get("levels")
    if not isinstance(levels, dict) or sorted(levels) != sorted(DIMENSIONS):
        return ["levels 必须恰好包含 A–E 五个维度"]
    for d, lv in levels.items():
        if lv is None:
            continue
        if isinstance(lv, bool) or not isinstance(lv, int) or lv not in (0, 1, 2, 3, 4):
            problems.append(f"{d} 等级 {lv!r} 不是 0–4 或 NR")
    if profile.get("attribution", "") not in ("",) + ATTRIBUTIONS:
        problems.append(f"attribution {profile.get('attribution')!r} 不在量规 §5.2 的三种判定内")
    behavior = profile.get("behavior", {})
    if behavior is None:
        behavior = {}
    if not isinstance(behavior, dict):
        problems.append("behavior 必须是 dict")
    else:
        for role, mode in behavior.items():
            if role not in BEHAVIOR_MODES:
                problems.append(f"behavior 声明了未知角色 {role!r}")
            elif mode not in BEHAVIOR_MODES[role]:
                problems.append(f"{role} 不允许声明行为模式 {mode!r}")
    return problems


def resolve_profile(scenario_id: str = "", scenario_title: str = "",
                    scenario: dict = None) -> Optional[dict]:
    """取情景画像：优先情景自带 `rubric_profile`（显式授权过的新数据），
    其次按 id、再按标题精确匹配预设画像；都没有返回 None（legacy_fallback）。"""
    if isinstance(scenario, dict):
        own = scenario.get("rubric_profile")
        if isinstance(own, dict) and not validate_profile(own):
            return {**own, "source": PROFILE_SOURCE_AUTHORED, "scenario_id": scenario.get("id", "")}
        scenario_id = scenario_id or scenario.get("id", "")
        scenario_title = scenario_title or scenario.get("title", "")
    hit = PRESET_RUBRIC_PROFILES.get(scenario_id or "")
    if hit is None and scenario_title:
        for sid, prof in PRESET_RUBRIC_PROFILES.items():
            if prof.get("title") == scenario_title:
                hit = prof
                break
    if hit is None:
        return None
    return {**hit, "source": PROFILE_SOURCE_AUTHORED, "scenario_id": scenario_id or ""}


def behavior_mode(profile: Optional[dict], role: str) -> Optional[str]:
    """某角色在该情景画像里声明的行为模式；未声明返回 None（套用通用模板）。"""
    return ((profile or {}).get("behavior") or {}).get(role) or None

