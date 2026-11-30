"""
Supervisor logic for multi-agent coordination
"""

from datetime import datetime
from .state import SharedState, Message, get_termination_params
from dataclasses import asdict
from .agents import create_agent
from .behavior_constraints import apply_behavior_constraints
from .llm_client import (get_preset_response, build_preset_context, tendency_pool_key,
                         pick_variant_index)
from .graph_builder import get_llm_client
from .rubric_profile import STATE_LEVELS

import re  # 导入正则表达式模块，用于过滤思考内容

# 导入思考内容过滤器
from .thinking_filter import filter_thinking_content, suspicious_think_markup


# ============================================================
# Agent name mapping
# ============================================================

AGENT_INFO = None  # 延迟初始化，由 _get_agent_info() 动态读取 AGENT_ROLE_MAP


def _get_agent_info(role_map: dict = None):
    """从 role_map 动态读取角色显示信息（支持自定义名称）。
    优先使用传入的 role_map（会话级），否则 fallback 全局 AGENT_ROLE_MAP。
    """
    _am = role_map if role_map else _get_global_am()
    return {
        "bully": {
            "name_cn": _am.get("bully", {}).get("name", "陈浩"),
            "name_en": "Bully",
        },
        "victim": {
            "name_cn": _am.get("victim", {}).get("name", "思远"),
            "name_en": "Victim",
        },
        "bystander_a": {
            "name_cn": _am.get("bystander_a", {}).get("name", "林雨桐"),
            "name_en": "BystanderA",
        },
        "bystander_b": {
            "name_cn": _am.get("bystander_b", {}).get("name", "赵磊"),
            "name_en": "BystanderB",
        },
    }


def _get_global_am():
    from .agents import AGENT_ROLE_MAP as _am
    return _am


# ============================================================
# Supervisor node logic
# ============================================================

def _offline_level(state: SharedState, agent_id: str) -> int:
    profile = getattr(state, "rubric_profile", None)
    levels = profile.get("levels") if isinstance(profile, dict) else {}
    dimension = "D" if agent_id == "victim" else "A"
    level = levels.get(dimension) if isinstance(levels, dict) else None
    if isinstance(level, bool) or not isinstance(level, int):
        return state.level
    value = state.victim_distress if dimension == "D" else state.attack_severity
    for index in range(5):
        if value <= STATE_LEVELS[dimension][index]:
            return index + 1
    return 5


def _supervisor_logic(state: SharedState) -> dict:
    """Main supervisor: decides who speaks, checks termination"""
    state.round += 1
    print(f"\n{'='*60}")
    print(f"  Round {state.round} - Supervisor")
    print(f"{'='*60}")

    # Check termination conditions
    # 轮首判定看到的是「上一轮结束时」的数据快照（round-1），
    # 与 StepRunner 评估后的本轮快照（round）分开计数，避免同一份数据被计两次。
    end_result = check_termination_once(state, snapshot_round=state.round - 1)
    if end_result["should_end"]:
        return {
            "finished": True,
            "termination_reason": end_result["reason"],
            "result_type": end_result.get("result_type", ""),
        }

    # Decide speaking order
    speaking_queue = _decide_speaking_order(state)
    state.speaking_queue = speaking_queue
    # StepRunner 不合并 supervisor 的返回值，路由状态必须同步原地更新。
    state.active_agent = speaking_queue[0] if speaking_queue else None
    state.agent_response = None

    names = [state.agent_memories[a].name for a in speaking_queue]
    print(f"  Speaking order: {names}")

    if speaking_queue:
        return {
            "active_agent": speaking_queue[0],
            "round": state.round,
            "speaking_queue": speaking_queue,
        }
    else:
        return {
            "active_agent": None,
            "round": state.round,
            "speaking_queue": [],
        }


def _check_termination(state: SharedState) -> dict:
    """Check if simulation should end.

    纯判定函数：每次调用都会按当前状态推进连续计数（供单测直接调用）。
    生产链路请使用 check_termination_once()，它保证同一轮数据只计数一次。
    """
    config = state.config
    params = get_termination_params(config)
    max_rounds = params["max_rounds"]
    min_rounds = params["min_rounds"]
    bully_stop_threshold = params["bullying_stopped_required"]
    interv_eff_threshold = params["intervention_effective_required"]
    crisis_threshold = params["victim_crisis_threshold"]
    crisis_rounds_threshold = params["victim_crisis_required"]

    result = {"should_end": False, "reason": ""}

    # Victim crisis → 调解失败
    if state.victim_distress >= crisis_threshold:
        state.victim_crisis_rounds += 1
        if state.victim_crisis_rounds >= crisis_rounds_threshold:
            result["should_end"] = True
            result["reason"] = f"受害者压力过大，调解失败。"
            result["result_type"] = "failure"
            print(f"  [TERM] {result['reason']}")
            return result
    else:
        state.victim_crisis_rounds = 0

    # Max rounds → 超时
    if state.round >= max_rounds:
        result["should_end"] = True
        result["reason"] = f"对话轮次已达上限，未能有效解决。"
        result["result_type"] = "timeout"
        print(f"  [TERM] {result['reason']}")
        return result

    # Bullying stopped → 调解成功
    # Phase 4：收敛不再只靠 bullying_intensity（派生值），改为查内部状态。
    # R10：收敛阈值可由 config convergence 段覆盖（缺省=工程初始值，须校准）
    # 阈值统一由 get_termination_params 提供，与 check_convergence / UI 同源。
    thr_attack = params["attack_frequency_max"]
    thr_intensity = params["bullying_intensity_max"]
    thr_safety = params["victim_safety_min"]
    thr_retaliation = params["retaliation_risk_max"]
    thr_followup = params["follow_up_status_min"]
    thr_distress = params["victim_distress_max"]

    # R26/R27：欺凌行为停止 = 欺凌强度与攻击频率双达标（二者强相关，均为用户可观测指标）。
    # R27 修复：victim_distress / retaliation_risk 不再作为阻止停止的硬门槛——
    # 实测「坚定制止」把强度压到 5% 以下但受害者压力未恢复时，会话会因这两个门槛
    # 永远无法停止、只能超时。它们改为只影响结束文案的分类（提醒教师后续仍需处理），
    # 不阻塞会话收敛；教师干预质量由报告端评分体现。
    activity_stopped = (
        state.attack_frequency < thr_attack
        and state.bullying_intensity < thr_intensity
    )
    intervention_effective = (
        state.victim_safety >= thr_safety
        and state.follow_up_status >= thr_followup
    )
    bullying_resolved = activity_stopped and intervention_effective
    if activity_stopped and state.round >= min_rounds:
        state.bullying_stopped_rounds += 1
        if state.bullying_stopped_rounds >= bully_stop_threshold:
            result["should_end"] = True
            # 结束文案按「未完成项」分类，如实提示后续仍需处理，但不阻塞停止
            if state.victim_distress >= thr_distress:
                result["reason"] = (f"欺凌行为已连续 {bully_stop_threshold} 轮停止，"
                                    f"但受害者压力仍未恢复（{state.victim_distress:.0%}），请继续关注安抚与支持。")
            elif state.retaliation_risk >= thr_retaliation:
                result["reason"] = (f"欺凌行为已连续 {bully_stop_threshold} 轮停止，"
                                    f"但仍存在报复风险，请注意隔离与后续跟进。")
            elif not intervention_effective:
                result["reason"] = (f"欺凌行为已连续 {bully_stop_threshold} 轮停止，"
                                    f"教师保护与跟进记录不足，按实际干预评分。")
            else:
                result["reason"] = f"欺凌现象停止，调解成功。"
            result["result_type"] = "success"
            print(f"  [TERM] {result['reason']}")
            return result
    elif state.attack_frequency >= thr_attack or state.bullying_intensity >= thr_intensity:
        state.bullying_stopped_rounds = 0

    # Effective intervention → 调解成功
    if state.last_intervention_effective and state.intervention_effective_rounds >= 0:
        state.intervention_effective_rounds += 1
        if state.intervention_effective_rounds >= interv_eff_threshold and bullying_resolved:
            result["should_end"] = True
            result["reason"] = f"干预持续有效，调解成功。"
            result["result_type"] = "success"
            print(f"  [TERM] {result['reason']}")
            return result
    else:
        state.intervention_effective_rounds = 0

    return result


def check_termination_once(state: SharedState, snapshot_round: int = None) -> dict:
    """生产链路使用的终止判定入口：同一份数据快照每轮至多计数一次。

    两个调用点：
      1) 轮首（_supervisor_logic）：数据快照 = 上一轮结束时，key = round-1；
      2) 本轮评估后（StepRunner.step）：数据快照 = 本轮结束时，key = round。
    因此「条件达成的当轮」即可结束，而同一份数据不会被重复累加。
    """
    key = state.round if snapshot_round is None else int(snapshot_round)
    if state.round > 0 and state.last_term_round == key:
        return {
            "should_end": False,
            "reason": state.termination_reason,
            "result_type": state.result_type,
            "skipped_duplicate_snapshot": True,
        }
    state.last_term_round = key
    return _check_termination(state)


def _decide_speaking_order(state: SharedState) -> list:
    """
    Coordinator.plan_round() — 按规则表决策每轮发言顺序

    规则表：
    | 场景                    | 发言顺序              | 触发原因               |
    |------------------------|----------------------|----------------------|
    | 第1轮/无干预             | 陈浩 → 赵磊          | bully_regular_turn    |
    | 高霸凌强度(>0.7)        | 陈浩主导             | bully_dominates       |
    | 好干预后                | 受害者/旁观者优先      | victim_feels_supported|
    | 差干预后                | 霸凌者可能加剧        | bully_escalates       |
    | 受害者压力大(>0.7)      | 受害者微弱反应        | victim_reacts         |

    约束：
    - 同一角色同一轮不会连续发言
    - 每轮至少3个角色候选（霸凌+受害者+至少1旁观者）
    - 霸凌者或被霸凌者每轮必须有一人入候选队列
    - v2026-11-14：入队候选一律产出一轮台词；规则只决定内容方向与强度，
      不再缩减人数（人数逻辑与本函数选人规则保持 5626edc 基线，未改动）
    - 霸凌者通常是第一个或主导发言
    - 每个角色应均衡参与，不会连续缺席多轮
    """
    import random
    ALL_AGENTS = ["bully", "victim", "bystander_a", "bystander_b"]
    queue = []

    # ---------- 计算本轮已发言角色（冷却） ----------
    current_round_msgs = [m for m in state.messages if m.round == state.round]
    just_spoke_this_round = set()
    for m in current_round_msgs:
        if m.sender_id in ALL_AGENTS and m.content not in ("沉默", ""):
            just_spoke_this_round.add(m.sender_id)

    # ---------- 计算各角色最近缺席轮数 ----------
    def rounds_since_spoke(agent_id):
        """计算某角色从上次发言到现在的轮数差"""
        agent_msgs = [m for m in state.messages if m.sender_id == agent_id and m.content not in ("沉默", "")]
        if not agent_msgs:
            # 首次发言 = 缺席了很多轮
            return state.round + 1
        last = agent_msgs[-1]
        return state.round - last.round

    # ---------- 获取干预状态 ----------
    has_intervention_last_round = any(
        m.sender_id == "teacher" and m.round == state.round - 1
        for m in state.messages
    )
    # Phase 4：不再用总分 60/40 阈值单独决定发言队列，改用 D1 作用强度（K(s)）。
    # R7：读取衰减后的「即时制止残余」，保证干预效果随时间减弱而非永久生效。
    # K_D1 高 = 有效制止 → 受害者/旁观者优先；K_D1 低且霸凌者仍具攻击性 → 霸凌者优先。
    K_D1 = max(getattr(state, 'immediate_stop_residual', 0.0), 0.0)
    _ad_cfg = (getattr(state, 'config', {}) or {}).get("agent_decision", {})
    _ad_cfg = _ad_cfg if isinstance(_ad_cfg, dict) else {}
    thr_good = float(_ad_cfg.get("good_intervention_min", 0.50))
    thr_bad = float(_ad_cfg.get("bad_intervention_max", 0.20))
    good_intervention = has_intervention_last_round and K_D1 >= thr_good
    bad_intervention = has_intervention_last_round and K_D1 < thr_bad

    # ---------- 轮换保护：确保缺席多的角色优先加入 ----------
    # 记录每轮的发言人数
    round_participants = {}
    for m in state.messages:
        if m.sender_id in ALL_AGENTS and m.content not in ("沉默", ""):
            r = m.round
            if r not in round_participants:
                round_participants[r] = set()
            round_participants[r].add(m.sender_id)

    def was_silent_last_round(agent_id):
        prev = state.round - 1
        return agent_id not in round_participants.get(prev, set())

    # ---------- 按规则表决策 ----------

    # 规则1: 第1轮 — 霸凌者率先，赵磊从众，受害者反应
    if state.round <= 1:
        queue = ["bully", "bystander_b", "victim"]

    # 规则2: 高霸凌强度 — 霸凌者主导，受害者反应，旁观者干预
    elif state.bullying_intensity > 0.7:
        queue = ["bully", "victim"]
        # 缺席轮次多的旁观者优先
        if "bystander_a" not in just_spoke_this_round:
            queue.append("bystander_a")
        elif was_silent_last_round("bystander_a") and "bystander_b" not in just_spoke_this_round:
            queue.append("bystander_b")

    # 规则3: 好干预后 — 受害者/旁观者优先，霸凌者可能收敛
    elif good_intervention:
        queue = ["victim", "bystander_a"]
        if "bully" not in just_spoke_this_round and random.random() < 0.6:
            queue.append("bully")

    # 规则4: 差干预后 — 霸凌者可能加剧
    elif bad_intervention:
        queue = ["bully", "victim", "bystander_a"]

    # 规则5: 受害者压力大 — 受害者反应，旁观者支持
    elif state.victim_distress > 0.7:
        queue = ["victim", "bystander_a"]
        if "bully" not in just_spoke_this_round:
            queue.append("bully")

    # ---------- 默认规则（兜底） ----------
    else:
        # 缺席越多的角色越优先加入
        absent_counts = {a: rounds_since_spoke(a) for a in ALL_AGENTS}
        priority = sorted(ALL_AGENTS, key=lambda a: absent_counts[a], reverse=True)

        for agent in priority:
            if agent in just_spoke_this_round:
                continue
            queue.append(agent)
            if len(queue) >= 3:
                break

    # ---------- 约束检查 ----------
    # 1. 去重
    queue = list(dict.fromkeys(queue))

    # 2. 霸凌者或受害者必须有一人参与
    if "bully" not in queue and "victim" not in queue:
        if "bully" not in just_spoke_this_round:
            queue.insert(0, "bully")
        elif "victim" not in just_spoke_this_round:
            queue.insert(0, "victim")
        else:
            queue.insert(0, "bully")

    # 3. 确保至少3人发言（避免单角色独白）
    if len(queue) < 3:
        for agent in ["bystander_a", "bystander_b", "victim", "bully"]:
            if agent not in queue and agent not in just_spoke_this_round:
                queue.append(agent)
                if len(queue) >= 3:
                    break

    # 4. 上限 4 人
    queue = queue[:4]

    # ---------- 日志 ----------
    names = [_get_agent_info(getattr(state, 'role_map', None)).get(a, {}).get("name_cn", a) for a in queue]
    reason = _classify_round_reason(state)
    print(f"  [{reason}] Speaking order: {' → '.join(names)}")

    return queue


def _classify_round_reason(state: SharedState) -> str:
    """返回本轮决策原因标签"""
    recent = state.get_recent_messages(4)
    has_intervention = any(m.sender_id == "teacher" for m in recent)
    # R7：与发言排队一致，读取衰减后的制止残余
    K_D1 = max(getattr(state, 'immediate_stop_residual', 0.0), 0.0)
    _ad_cfg = (getattr(state, 'config', {}) or {}).get("agent_decision", {})
    _ad_cfg = _ad_cfg if isinstance(_ad_cfg, dict) else {}
    thr_good = float(_ad_cfg.get("good_intervention_min", 0.50))
    thr_bad = float(_ad_cfg.get("bad_intervention_max", 0.20))

    if state.round <= 1:
        return "bully_regular_turn"
    if state.bullying_intensity > 0.7:
        return "bully_dominates"
    if has_intervention and K_D1 >= thr_good:
        return "victim_feels_supported"
    if has_intervention and K_D1 < thr_bad:
        return "bully_escalates"
    if state.victim_distress > 0.7:
        return "victim_reacts_to_attack"
    return "default_turn"


def _route_to_agents(state: SharedState) -> str:
    """Route to next node based on active_agent"""
    if state.finished:
        return "end"

    active = state.active_agent
    if active is None:
        return "evaluate"

    routing = {
        "bully": "bully",
        "victim": "victim",
        "bystander_a": "bystander_a",
        "bystander_b": "bystander_b",
    }

    return routing.get(active, "evaluate")


# ============================================================
# Agent node logic - 增强版思考内容过滤
# ============================================================

# 不传 client 的兼容节点仍使用全局；显式 None 必须保持离线。
_DEFAULT_CLIENT = object()


def _unusable_response(response) -> bool:
    if not isinstance(response, str) or not response.strip():
        return True
    if "LLM暂时不可用" in response:
        return True
    bare = re.sub(r'[\s\W_]+', '', response).lower()
    return not bare or bare in {"silence", "silent", "沉默", "不发言", "不回应", "不需要回应", "保持沉默", "无言", "不说话"}


def _net_len(text) -> int:
    """去标点净字数（与 5626edc 质量基线的度量口径一致）。"""
    return len(re.sub(r'[\s\W_]+', '', text or ""))


def _speech_present(text) -> bool:
    """括注之外是否还有可听见的台词（防止『纯动作无台词』蒙混过关）。"""
    stripped = re.sub(r'[（(][^）)）]*[）)]', '', text or "")
    return bool(re.sub(r'[\s\W_]+', '', stripped))


def _last_other_message(state: SharedState, agent_id: str):
    for m in reversed(state.messages):
        if m.sender_id != agent_id and m.content:
            return m
    return None


def _session_persona(state: SharedState, agent_id: str) -> dict:
    """当前会话该角色的人设（情景 cast → 前端自定义覆盖后的 role_map 副本）。

    只有 cast/自定义过人才会有 personality；缺失时返回 {}，由兜底链按角色
    默认语气处理（立场记 neutral，即不改可选池，只换腔）。
    """
    role_map = getattr(state, "role_map", None) or {}
    entry = role_map.get(agent_id) or {}
    if not isinstance(entry, dict):
        return {}
    personality = entry.get("personality")
    return personality if isinstance(personality, dict) else {}


def _agent_logic(state: SharedState, agent_id: str,
                 llm_client=_DEFAULT_CLIENT, use_llm: bool = True) -> dict:
    """候选执行时只决策一次；规则只决定内容方向与强度，不再决定发言资格。

    v2026-11-14：删除 should_speak=False 拦截分支——队列里的每个 agent 一律
    进入生成，发言人数回到 5626edc 基线（每轮 3-4 条），不再出现 0 人轮。
    决策记录仍保留规则原始判断（rule_decision 内含 should_speak/reasoning/
    confidence）与 reaction_tendency。
    v2026-11-14（输出质量修复）：规则块只注入一次且降权；user prompt 复原 5626edc
    的「只输出一段发言」语义；other_speech 不再截 60 字；恢复 raw/after filter
    两条 [DEBUG] 日志，并把 raw_len / kept_len / source 写进决策证据。
    """
    new_queue = [a for a in state.speaking_queue if a != agent_id]
    result = {
        "active_agent": new_queue[0] if new_queue else None,
        "speaking_queue": new_queue,
        "agent_response": None,
    }
    # 兼容节点重入/补队也不能再次抽样或重复决策。
    if any(d["round"] == state.round and d["agent_id"] == agent_id
           for d in state.decision_log):
        return result

    agent = create_agent(agent_id, llm_client=None, use_llm=False)
    agent.name = _get_agent_info(state.role_map)[agent_id]["name_cn"]
    agent_name = agent.name
    decision = agent.decide(state)
    # BSIAR：量规画像只筛「不允许出现的行为」，不改发言资格与概率策略；
    # 无画像情景（自定义/共享）原样返回。
    decision, constraint_note = apply_behavior_constraints(decision, state, agent_id)
    raw_decision = asdict(decision)
    # 人人都有倾向：decide 各分支均已给出；此处仅作防漏网的兜底。
    tendency = decision.reaction_tendency
    if not tendency:
        tendency = {
            "bully": "provoke",
            "victim": "endure_quietly",
            "bystander_a": "observe_quiet",
            "bystander_b": "observe_quiet",
        }.get(agent_id, "observe_quiet")
    recent_ids = {id(m) for m in state.get_recent_messages(4)}
    evidence = {
        "round": state.round,
        "agent_id": agent_id,
        "name": agent_name,
        "input_window": [
            {"message_index": i, "sender_id": m.sender_id, "round": m.round}
            for i, m in enumerate(state.messages) if id(m) in recent_ids
        ],
        "history_message_count": len(state.messages),
        "rule_decision": raw_decision,
        "reaction_tendency": tendency,
        "produced_message": False,
        "generation_source": "pending",
        "raw_len": 0,
        "kept_len": 0,
    }
    state.decision_log.append(evidence)
    result["decision_log"] = state.decision_log

    if not use_llm:
        llm_client = None
    elif llm_client is _DEFAULT_CLIENT:
        llm_client = get_llm_client()

    # 离线变体池轮转：同会话同「倾向×档×角色」不逐字复读（决策证据记录已用序号）。
    # 任务#50：槽位上下文必须先于 pool_key/序号构造，因为「人设立场 + 当前情景道具」
    # 会改变可选池大小；pick 与 render 必须共用同一口径，否则序号取模撞车。
    last_other = _last_other_message(state, agent_id)
    existing_text = "\n".join(m.content for m in state.messages)
    history_mentioned = any(mark in existing_text for mark in
                            ("以前也发生过", "之前也有过", "之前也见过", "最近总是这样", "反复很久"))
    relation_mentioned = any(mark in existing_text for mark in
                             ("我说了算", "说得上话", "不敢不听", "不敢轻易拒绝", "很难拒绝",
                              "很难当面拒绝", "不想惹麻烦"))
    impairment_mentioned = any(mark in existing_text for mark in
                               ("难以正常学习", "很难正常学习", "无法正常学习", "很难正常上学"))
    offline_level = _offline_level(state, agent_id)
    slot_context = build_preset_context(
        agent_id=agent_id, level=offline_level, agent_name=agent_name,
        other_name=(last_other.sender_name if last_other else ""),
        other_content=(last_other.content if last_other else ""),
        scenario_text=f"{state.scenario_title or ''} {state.scenario_description or ''}",
        persona=_session_persona(state, agent_id),
        rubric_profile=getattr(state, "rubric_profile", None),
        history_mentioned=history_mentioned,
        relation_mentioned=relation_mentioned,
        impairment_mentioned=impairment_mentioned,
    )
    pool_key = tendency_pool_key(tendency, offline_level, agent_id)
    used_indices = [d.get("variant_index") for d in state.decision_log
                    if d.get("pool_key") == pool_key and isinstance(d.get("variant_index"), int)]
    variant_index = pick_variant_index(tendency, offline_level, used_indices, agent_id,
                                      slot_context)
    evidence["pool_key"] = pool_key
    evidence["variant_index"] = variant_index
    # 记录槽位上下文，便于事后复现离线变体（也是「为何是这句」的直接证据）。
    evidence["slot_context"] = dict(slot_context)
    # 人设证据：降级台词为什么是这个腔、筛掉了哪一档，看这两栏即可复核。
    evidence["persona_word"] = slot_context.get("sw", "")
    evidence["persona_stance"] = slot_context.get("_stance", "neutral")
    # 量规约束证据：这一轮倾向是否被画像修正、依据哪条规则
    evidence["behavior_constraint"] = constraint_note

    source = "preset_offline"
    raw_text = ""
    response = None
    if llm_client is not None:
        from .prompts import build_system_prompt, build_conversation_context
        msg_dicts = [m.to_dict() for m in state.get_recent_messages(6)]
        context = build_conversation_context(msg_dicts)
        prompt = build_system_prompt(
            agent_id, offline_level, context,
            scenario_title=state.scenario_title,
            scenario_description=state.scenario_description,
            role_map=state.role_map,
            round_num=state.round,
            bullying_intensity=state.bullying_intensity,
            victim_distress=state.victim_distress,
            decision=raw_decision,
            reaction_tendency=tendency,
            rubric_profile=getattr(state, "rubric_profile", None),
        )
        try:
            # 本轮已出现的发言：不再截 60 字，模型要能引用/反驳对方原话
            current_round_msgs = [m for m in state.messages if m.round == state.round and m.sender_id != agent_id]
            other_speech = ""
            if current_round_msgs:
                other_speech = "\n\n【本轮其他角色已说的话】\n" + "\n".join(
                    f"- {m.sender_name}：{m.content[:240]}" for m in current_round_msgs
                )
                other_speech += "\n请针对上面最相关的一句作出你自己的具体回应，说你自己的一段话，不要照抄、不要重复已出现的台词。"
            from .prompts import (TENDENCY_LABEL_CN, AGGRESSIVE_FOLLOWER_AVOID_LABEL,
                                  is_aggressive_follower_context)
            tendency_cn = TENDENCY_LABEL_CN.get(tendency, "按本轮规则给定的反应方向")
            # 任务#82 B 线：s6 攻击型从众格即使本轮走 avoid，user 首句也不得钉成
            # 「打哈哈装作不知情」的懦弱方向；只在该门控格替换，其他角色/情景不变。
            if (tendency == "avoid" and is_aggressive_follower_context(
                    agent_id, getattr(state, "scenario_title", ""),
                    getattr(state, "role_map", None))):
                tendency_cn = AGGRESSIVE_FOLLOWER_AVOID_LABEL
            response = llm_client.chat([
                {"role": "system", "content": prompt},
                {"role": "user", "content": (
                    f"请直接说出你作为「{agent_name}」的发言内容（本轮反应方向：{tendency_cn}）。"
                    f"{other_speech}\n\n"
                    "重要提醒：只输出你的一段发言，2–4 句连成一段、单段成文，"
                    "包含动作神态 + 说出口的话 + 对上一条相关发言的具体回应，"
                    "不要输出思考过程，不要输出其他角色的台词。"
                )},
            ])
            source = "llm"
            # 恢复 5626edc 的两条 [DEBUG]：原始返回 / 过滤后，便于事后量化降级率与腰斩率
            raw_text = response if isinstance(response, str) else str(response or "")
            print(f"  [DEBUG] {agent_name} LLM raw: {repr(raw_text[:200])}")
            evidence["raw_len"] = _net_len(raw_text)
            if _unusable_response(raw_text):
                source = "preset_invalid_response"
                response = None
            else:
                response = filter_thinking_content(raw_text, agent_name)
                print(f"  [DEBUG] {agent_name} after filter: {repr(response[:100])}")
                evidence["kept_len"] = _net_len(response)
                # v2026-11-14（Blocker 修复）：think 守卫必须看**过滤前**的 raw_text。
                # 旧写法 re.search(r"</?think\b", response) 查的是过滤后文本——标签早被
                # 删光，守卫恒不触发；未闭合/嵌套的 think 于是把整段推理留在台词里，
                # 还能同时骗过 _unusable_response 与 _speech_present，统计上也看不出降级。
                leaked = suspicious_think_markup(raw_text, response)
                evidence["think_leak_suspect"] = leaked
                if leaked or _unusable_response(response) or not _speech_present(response):
                    source = "preset_filtered_response"
                    response = None
        except Exception as e:
            # 只落异常类型名作为摘要（不落 message 文本，避免 base_url/密钥随异常外泄）。
            evidence["error_type"] = type(e).__name__
            evidence["error"] = type(e).__name__
            print(f"  [{agent_name}] LLM error: {type(e).__name__}")
            source = "preset_error"
            response = None

    if response is None:
        response = get_preset_response(agent_id, offline_level, reaction_tendency=tendency,
                                       used=used_indices, context=slot_context)
        evidence["kept_len"] = _net_len(response)
    evidence["produced_message"] = True
    evidence["generation_source"] = source
    print(f"  [{agent_name}] says: {response[:50]}...")

    msg = Message(
        sender_id=agent_id,
        sender_name=agent_name,
        role=agent_id,
        content=response,
        timestamp=datetime.now().strftime("%H:%M:%S"),
        round=state.round,
        decision=dict(evidence),
    )

    # 更新记忆
    if agent_id in state.agent_memories:
        memory = state.agent_memories[agent_id]
        memory.speaking_count += 1
        memory.last_spoke_at = msg.timestamp

        if agent_id == "victim":
            from .evaluator_node import detect_emotions
            emotions = detect_emotions(response)
            if emotions:
                memory.current_mood = emotions[0]
                memory.mood_history.append({
                    "timestamp": msg.timestamp,
                    "mood": emotions[0],
                })

    result.update({
        "messages": state.messages + [msg],
        "pending_messages": state.pending_messages + [msg],
        "agent_response": response,
    })
    return result


# ============================================================
# Backward-compatible exports
# ============================================================

def supervisor_node(state: SharedState) -> dict:
    return _supervisor_logic(state)


def route_to_agents(state: SharedState) -> str:
    return _route_to_agents(state)


def create_agent_node(agent_id: str):
    def node(state: SharedState) -> dict:
        return _agent_logic(state, agent_id)
    return node


def bully_node(state: SharedState) -> dict:
    return _agent_logic(state, "bully")


def victim_node(state: SharedState) -> dict:
    return _agent_logic(state, "victim")


def bystander_a_node(state: SharedState) -> dict:
    return _agent_logic(state, "bystander_a")


def bystander_b_node(state: SharedState) -> dict:
    return _agent_logic(state, "bystander_b")
