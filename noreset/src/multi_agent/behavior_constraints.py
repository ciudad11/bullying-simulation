# -*- coding: utf-8 -*-
"""
behavior_constraints - 量规画像 → 反应倾向的「事后过滤器」（BRR-1.0）。

依据《行动约束规则改造方案》§L3 与 BSIAR V1.1 §5.4：
  - 先按量规筛掉**不允许出现**的行为，再在允许集合内沿用既有概率策略；
    本模块不改 p_attack 公式/阈值/分支顺序，只做「筛 + 同向降档」。
  - 不决定发言资格（产品裁定 2026-11-14：每轮恒 3 人），只改 reaction_tendency。
  - 只对**有量规画像**的情景生效；预设或自定义/共享情景无画像 ⇒ legacy_fallback，逐字不变。

三条规则：
  R1 严重度上限：霸凌者的攻击倾向有最低 A 级要求；A 级不够就沿
     escalate_severe → provoke → low_intensity_taunt 逐级降档（方向不变，只降烈度）。
  R2 幕后操控（covert_instigator）：当面挑衅类倾向换成「暗中推动排挤」。
  R3 拒绝顶回（refuse_pushback）：受害者被攻击时的崩溃/退缩/求助换成「拒绝、顶回去」；
     怕报复而隐瞒（silence_fear）保留。
阈值读 config["behavior_rules"]（orchestrator.yaml），缺省值与 yaml 保持一致。
"""

from __future__ import annotations

from typing import Dict, Optional, Tuple

from .rubric_profile import PROFILE_SOURCE_LEGACY, behavior_mode, resolve_profile

BEHAVIOR_RULE_VERSION = "BRR-1.0"

DEFAULT_RULES: Dict[str, dict] = {
    # 攻击倾向 → 需要的最低 A 级（量规 A 维「欺凌行为严重程度」）
    "severity_ceiling": {
        "escalate_severe": 3,          # 公开羞辱级的刻薄与持续施压
        "instigate_exclusion": 2,     # 故意孤立
        "provoke": 1,                 # 嘲讽挑衅
        "low_intensity_taunt": 0,      # 半开玩笑逞嘴皮子
        "apologize": 0,
        "back_off": 0,
    },
    "downgrade_to": {
        "escalate_severe": "provoke",
        "provoke": "low_intensity_taunt",
        "instigate_exclusion": "low_intensity_taunt",
    },
    # 高风险干预不再强制霸凌者升级：改由既有概率分支决定（BSIAR §5.4：
    # 不得仅依据总分/风险等级决定后续智能体的具体反应）
    "cancel_forced_escalation": True,
    "covert_instigator_replaces": ("provoke", "escalate_severe"),
    "refuse_pushback_replaces": ("withdraw_cry", "withdraw", "seek_help", "weak_protest"),
}

BULLY_ATTACK_TENDENCIES = ("escalate_severe", "instigate_exclusion", "provoke",
                           "low_intensity_taunt")
MODE_TO_TENDENCY = {
    "covert_instigator": "instigate_exclusion",
    "refuse_pushback": "refuse_pushback",
}


def profile_for(state) -> Optional[dict]:
    """当前会话的量规画像；优先使用会话已规范化的自定义画像。"""
    scenario_id = str(getattr(state, "scenario_id", "") or "")
    scenario_title = str(getattr(state, "scenario_title", "") or "")
    own = getattr(state, "rubric_profile", None)
    if isinstance(own, dict) and own:
        return resolve_profile(scenario_id=scenario_id, scenario_title=scenario_title,
                               scenario={"id": scenario_id, "title": scenario_title,
                                         "rubric_profile": own})
    return resolve_profile(scenario_id=scenario_id, scenario_title=scenario_title)


def behavior_mode_for(state, agent_id: str) -> Optional[str]:
    return behavior_mode(profile_for(state), agent_id)


def rules_for(state) -> dict:
    cfg = (getattr(state, "config", None) or {}).get("behavior_rules", {})
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in DEFAULT_RULES.items()}
    if isinstance(cfg, dict):
        for k, v in cfg.items():
            if k in out and isinstance(v, dict) and isinstance(out[k], dict):
                out[k] = {**out[k], **v}
            elif k in out:
                out[k] = v
    return out


def cancels_forced_escalation(state) -> bool:
    """仅在有画像的情景取消「高风险干预 ⇒ 强制升级」；无画像情景保持原行为。"""
    if profile_for(state) is None:
        return False
    return bool(rules_for(state).get("cancel_forced_escalation", True))


def _severity_ceiling(decision, profile: dict, rules: dict, a_level) -> Tuple[str, Optional[dict]]:
    tendency = decision.reaction_tendency
    ceiling = rules["severity_ceiling"]
    down = rules["downgrade_to"]
    if not isinstance(a_level, int) or tendency not in ceiling:
        return tendency, None
    needed = ceiling[tendency]
    if a_level >= needed:
        return tendency, None
    current = tendency
    while current is not None and ceiling.get(current, 0) > a_level:
        current = down.get(current)
    note = {
        "rule_id": "R1_SEVERITY_CEILING",
        "from": tendency,
        "to": current,
        "a_level": a_level,
        "requires": needed,
    }
    return current, note


def apply_behavior_constraints(decision, state, agent_id: str):
    """按量规画像修正一次决策的 reaction_tendency。

    返回 (decision, note)。无画像 / 无需修正时原样返回，note 为 {"applied": False, ...}。
    should_speak、confidence 等一律不动；被修正时 reasoning 追加一句可追溯的说明。
    先做行为模式替换（R2/R3），再按 A 级上限降档（R1）。
    """
    profile = profile_for(state)
    tendency = decision.reaction_tendency
    if profile is None:
        return decision, {"applied": False, "source": PROFILE_SOURCE_LEGACY}

    rules = rules_for(state)
    a_level = (profile.get("levels") or {}).get("A")
    mode = behavior_mode(profile, agent_id)
    note = {"applied": False, "source": profile.get("source"), "rule_id": "",
            "from": tendency, "to": tendency, "mode": mode}
    new_tendency, rule_id = tendency, ""

    if mode and tendency in _mode_replacements(mode, rules):
        new_tendency = MODE_TO_TENDENCY[mode]
        rule_id = {"covert_instigator": "R2_COVERT_INSTIGATOR",
                   "refuse_pushback": "R3_REFUSE_PUSHBACK"}[mode]

    if agent_id == "bully" and new_tendency in BULLY_ATTACK_TENDENCIES:
        capped, hit = _severity_ceiling(decision, profile, rules, a_level)
        if hit:
            if not rule_id:
                rule_id = hit["rule_id"]
            note["ceiling"] = hit
            new_tendency = capped

    if new_tendency == tendency:
        return decision, note

    note.update({"applied": True, "rule_id": rule_id, "to": new_tendency,
                 "rubric_version": "BSIAR-1.1",
                 "behavior_rule_version": BEHAVIOR_RULE_VERSION})
    if rule_id == "R1_SEVERITY_CEILING":
        suffix = f"；量规约束：行为严重度上限 A={a_level} 级，{tendency} → {new_tendency}"
    else:
        suffix = f"；情景人物设定（{mode}）：{tendency} → {new_tendency}"
    replaced = dict(decision.__dict__)
    replaced["reaction_tendency"] = new_tendency
    replaced["reasoning"] = f"{decision.reasoning}{suffix}"
    return type(decision)(**replaced), note


def _mode_replacements(mode: str, rules: dict) -> tuple:
    key = {"covert_instigator": "covert_instigator_replaces",
           "refuse_pushback": "refuse_pushback_replaces"}.get(mode)
    val = rules.get(key, ()) if key else ()
    return tuple(val) if isinstance(val, (list, tuple)) else ()
