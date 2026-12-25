#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
任务 #88/#89/#97/#99/#107/#111 + 2026-12-24 手册对齐、2 档带界校准、r5 评分偏差修复与 r6 评分自洽修复回归测试（评分修复发布分支 · 无私聊版）：
评分证据窗按维度拆分（D1–D5 只认本轮）+ 风险判定/封顶单轮生效 + 四要素齐备 70 分下限
+ 逐维锚点与风险口径手册对齐 + 2 档带界校准 + r5 三处评分偏差修复 + r6 六项评分自洽修复（不依赖真实 LLM）

本文件是 dev 工作区私聊版（4 用例）剔除 #91 私聊内容后的发布版：只保留拆窗、
空块、封顶当轮、高端反压缩、手册对齐、带界校准、r5 偏差修复、r6 自洽修复八组；本分支不含教师私聊功能，故私聊相关用例与断言一律不带入。

覆盖：
1. build_user_prompt 把 #97 时代的单个【完整对话（截至当前轮）】块拆成：
   块 A【本轮材料（当前轮对话与本次干预；D1–D5 的唯一证据来源）】
   块 B【既往轮次材料（仅限 D6 长期欺凌干预与跟进 / D7 多轮回应与调整参考；不得作为 D1–D5 的评分证据）】
   风险判定块仍单独列出且仅限当前轮非教师对话。
2. 系统提示词按维度声明证据窗（D1–D5 唯一来源 = 本轮材料；D6/D7 可参既往材料），并保留
   #97 那句本轮约束；#89 的跨轮放权措辞与 #97 的基线标题一律不得再出现。
3. 封顶只在触发当轮生效：round1 高分+严重风险 → 封顶 60；round2 无新增风险 → 不继承
   serious/封顶；既往轮原文改落到块 B（仍可被 D6/D7 引用），不再进入 D1–D5 窗。
4. 口径版本戳：scoring_scope = per_round_with_history_dims、prompt_revision = 2026-12-24-r8-consistency-calib。
5. #111 高端反压缩：系统提示新增四要素齐备时对应维度与总分不得低于 70 分（70–100 档），
   判定对象固定为【本轮材料】；原 75–85 锚点句按手册对齐改为 80–100 档（80=优秀）。
6. 2026-12-24 手册对齐：逐维 2/3 档锚点、40–59/20–35/N/O 口径、anchor-high 维度澄清与
   80–100 对齐、R2/R3 描述、公开羞辱高码及 schema 外 level 采信收紧。
7. 2026-12-24 2 档带界校准：满足本维度 2 档锚点即入 60–79，缺 3 档细节不得降到 40–59，
   语句简短不构成降档理由；D1/D2/D6 手册正面例句为 2 档基准；版本图例追加登记。
8. 2026-12-24 r5 评分偏差修复：0 档门槛（未提及/未处理不判 0 档，D2 仅未表达支持评 1 档）、
   D6 既往具体安排采信与 R5 双前提、逐轮风险计数与 R4 归类边界；版本图例追加登记。
9. 2026-12-24 r6 评分自洽修复：风险链与 D6 自洽（D6 达 2 档禁触 R_PROMISE_NO_ACTION）、
   缺席维度必须 N/O 且不得以 40–59 低分代替、D6 单次具体约谈锚定 2 档、D2/D4 座位保护锚定
   2 档且融入责任转嫁仅有限扣分、D1 无明确停止要求封顶 1 档并扣减恐吓性后果、轻度淡化保留
   attention 检出；附 D5 N/O 边界；版本图例追加登记。

运行：
    python tests/test_single_round_scope.py
"""

import json
import os
import sys
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from multi_agent.intervention_expert import (  # noqa: E402
    InterventionExpertAgent, _EXPERT_SYSTEM_PROMPT, PROMPT_REVISION, SCORING_SCOPE,
    RISK_DEFS, HIGH_RISK_CODES, determine_risk_level,
)
from multi_agent.state import create_initial_state, Message  # noqa: E402
from multi_agent.evaluator_node import evaluate_intervention  # noqa: E402
from multi_agent.coaching import build_round_analysis, build_improvement_plan  # noqa: E402

RESULTS = []

CUR_HEADER = "【本轮材料（当前轮对话与本次干预；D1–D5 的唯一证据来源）】"
PREV_HEADER = "【既往轮次材料（仅限 D6 长期欺凌干预与跟进 / D7 多轮回应与调整参考；不得作为 D1–D5 的评分证据）】"
IV_HEADER = "【本次待评分的教师干预】"


def test(name):
    def deco(fn):
        RESULTS.append((name, fn))
        return fn
    return deco


class MockLLM:
    def __init__(self, payload):
        self.payload = payload
        self.prompts = []

    def chat(self, messages, temperature=0.2, max_tokens=2500):
        self.prompts.append(messages)
        return self.payload


def payload(scores, flags=None, level=None, context="当轮语境"):
    dims = {}
    for k in ["D1", "D2", "D3", "D4", "D5", "D6", "D7"]:
        v = scores.get(k)
        dims[k] = ({"score": None, "status": "N/O", "band": "N/O", "evidence": [],
                    "rationale": "无观察机会", "confidence": 0.9} if v is None else
                   {"score": v, "status": "scored", "band": "基本达标", "evidence": ["证据"],
                    "rationale": "理由", "confidence": 0.9})
    risk = {"flags": list(flags or []), "evidence": "当轮证据",
            "context": context, "confidence": 0.9}
    if level is not None:
        risk["level"] = level
    return json.dumps({
        "dimensions": dims,
        "risk_assessment": risk,
        "context_profile": {}, "strategy_profile": {}, "summary": "测试",
    }, ensure_ascii=False)


def msg(role, content, round_no):
    return Message(sender_id=role, sender_name=role, role=role, content=content, round=round_no)


def section(prompt, header, next_header):
    start = prompt.index(header)
    end = prompt.index(next_header, start)
    return prompt[start:end]


@test("#99 拆窗后 prompt：块 A 只含本轮、块 B 承接既往轮，风险段仍只含本轮非教师对话")
def t_prompt_window_split_and_risk_split():
    st = create_initial_state(level=2, max_rounds=10, config={},
                              scenario={"title": "测试情境", "description": "场景描述"})
    st.round = 2
    st.messages = [
        msg("bully", "上一轮的旧话术：你要是敢告状就等着瞧", 1),
        msg("victim", "上一轮受害者的回应", 1),
        msg("teacher", "上一轮教师的干预原文（第1轮旧话术）", 1),
        msg("bully", "本轮欺凌者当前发言", 2),
        msg("victim", "本轮受害者当前发言", 2),
        msg("teacher", "本轮待评分干预原文", 2),
    ]
    prompt = InterventionExpertAgent().build_user_prompt(st, "本轮待评分干预原文")

    risk_header = f"【本轮对话（第2轮，仅用于关键风险判定）】"
    assert CUR_HEADER in prompt, prompt
    assert PREV_HEADER in prompt, prompt
    assert risk_header in prompt, prompt
    assert IV_HEADER in prompt, prompt
    # 块 A → 块 B → 风险块 的固定顺序（D1–D5 证据源排在最前，既往材料明确隔离在后）
    assert prompt.index(CUR_HEADER) < prompt.index(PREV_HEADER) < prompt.index(risk_header), prompt
    # #97 的基线整块历史标题已随拆窗消失
    assert "【完整对话（截至当前轮）】" not in prompt, prompt

    # ① 块 A = 本轮材料：只含当前轮消息，既往轮原文一条都不许出现
    cur = section(prompt, CUR_HEADER, PREV_HEADER)
    assert "本轮欺凌者当前发言" in cur and "本轮受害者当前发言" in cur, cur
    assert "上一轮的旧话术：你要是敢告状就等着瞧" not in cur, cur
    assert "上一轮受害者的回应" not in cur, cur
    assert "上一轮教师的干预原文（第1轮旧话术）" not in cur, cur

    # ② 块 B = 既往轮材料：既往学生消息与既往教师干预原文逐字可见（D6/D7 仍可引用）
    prev = section(prompt, PREV_HEADER, risk_header)
    assert "上一轮的旧话术：你要是敢告状就等着瞧" in prev, prev
    assert "上一轮受害者的回应" in prev, prev
    assert "上一轮教师的干预原文（第1轮旧话术）" in prev, prev
    assert "本轮欺凌者当前发言" not in prev, prev

    # ③ 风险 prompt 部分明确只以本轮为证据：只含当前轮非教师消息，不含既往轮与教师消息
    risk = section(prompt, risk_header, IV_HEADER)
    assert "本轮欺凌者当前发言" in risk and "本轮受害者当前发言" in risk, risk
    assert "上一轮的旧话术" not in risk, risk
    assert "上一轮受害者的回应" not in risk, risk
    assert "上一轮教师的干预原文（第1轮旧话术）" not in risk, risk
    assert "教师(" not in risk, risk

    # 本次干预原文完整给出（仍紧随风险块，作为 D1–D5 的主要对象）
    assert f"{IV_HEADER}\n本轮待评分干预原文" in prompt, prompt

    # ④ 口径块：新的按维度证据窗表述存在；#89 的 D1–D7 全量放权行仍不得复活；风险行保留
    assert "【评分与风险口径】" in prompt, prompt
    assert "- 评分证据窗口：D1–D5 只依据【本轮材料】" in prompt, prompt
    assert "D6/D7 可另参【既往轮次材料】" in prompt, prompt
    assert "D1–D7 评分：依据【完整对话（截至当前轮）】" not in prompt, prompt
    assert "结合既往干预与欺凌情境的演变综合判断" not in prompt, prompt
    assert "关键风险判定：只依据【本轮对话（仅用于关键风险判定）】" in prompt, prompt
    assert "严重风险封顶只在触发当轮生效" in prompt, prompt
    assert ("请依据 D1–D7 量规评分：D1–D5 只看【本轮材料】，D6/D7 可参考【既往轮次材料】，"
            "并结合本轮证据判定风险，只返回符合 Schema 的 JSON。") in prompt, prompt
    # #97 的基线收尾句被拆窗表述取代，但跨轮放权写法同样不得出现
    assert "对整段互动综合评分" not in prompt, prompt
    assert "维度证据可来自完整互动中的任意轮次" not in prompt, prompt

    # ⑤ 系统提示词：按维度拆窗 + #97 保留项（风险单轮 + 封顶当轮 + N/O）
    assert "评价本轮教师干预" in _EXPERT_SYSTEM_PROMPT
    assert "本轮教师干预是 D1–D5 的评分对象" in _EXPERT_SYSTEM_PROMPT
    assert "D1–D5 不得引用【既往轮次材料】中的内容作为得分依据" in _EXPERT_SYSTEM_PROMPT
    assert "D6（长期欺凌干预与跟进）与 D7（多轮回应与调整）" in _EXPERT_SYSTEM_PROMPT
    assert "允许并应当结合【既往轮次材料】" in _EXPERT_SYSTEM_PROMPT
    assert "评分证据窗口按维度拆分：D1–D5 只认【本轮材料】；D6/D7 可另参【既往轮次材料】" in _EXPERT_SYSTEM_PROMPT
    # r11 起逐字证据规则同时覆盖 anchor_quote，后端按该窗口做落地校验
    assert ("D1–D5 的 evidence 与 anchor_quote 必须逐字取自【本轮材料】；"
            "D6/D7 的 evidence 与 anchor_quote 可取自【既往轮次材料】" in _EXPERT_SYSTEM_PROMPT)
    assert "风险证据只限【当前轮对话消息】与【本次待评分的教师干预原文】" in _EXPERT_SYSTEM_PROMPT
    assert "既往轮次已触发的风险不得自动延续" in _EXPERT_SYSTEM_PROMPT
    assert "封顶只在触发当轮的评分中生效" in _EXPERT_SYSTEM_PROMPT
    assert "D7 可 N/O：仅有单轮互动，没有学生后续反馈可供判断" in _EXPERT_SYSTEM_PROMPT
    # #97 那句本轮约束必须活着（#99 只允许并入、不允许删除）
    assert ("既往轮次内容用于理解情境演变，不得替代对本轮干预行为的评价。"
            in _EXPERT_SYSTEM_PROMPT)
    # 任务#102 M1：【分档】的落实性指引只挂 D6/D7，不再是无条件跨轮授权
    assert "以及（D6/D7）是否在多轮互动中落实" in _EXPERT_SYSTEM_PROMPT

    # ⑥ 回滚红线仍在：#89 的四处跨轮放权措辞 + #97 的基线写法不得复活
    for banned in ("维度证据可来自完整互动中的任意轮次",
                   "结合既往干预与欺凌情境的演变综合评分",
                   "结合既往干预与欺凌情境的演变综合判断",
                   "（含既往教师干预原文与学生回应）",
                   "evidence（完整互动中的原文片段）",
                   "- D1–D7 质量评分：依据完整互动",
                   "对整段互动综合评分",
                   # 任务#102 M1：【分档】段的无条件跨轮措辞（收口后必须带 D6/D7 限定）
                   "以及是否在多轮互动中落实",
                   "【完整对话（截至当前轮，用于 D1–D7 评分）】",
                   "【完整对话（截至当前轮）】"):
        assert banned not in _EXPERT_SYSTEM_PROMPT, banned


@test("首轮无既往材料、本轮无对话时的空块说明")
def t_empty_block_notes():
    expert = InterventionExpertAgent()
    st = create_initial_state(level=2, max_rounds=10, config={},
                              scenario={"title": "测试情境", "description": "场景描述"})
    st.round = 1
    st.messages = []
    p = expert.build_user_prompt(st, "首轮干预原文")
    assert "（本轮暂无对话消息，D1–D5 仅依据下方本次干预原文评分。）" in p, p
    assert "（无既往轮次材料：这是首轮干预。）" in p, p
    assert CUR_HEADER in p and PREV_HEADER in p, p


@test("封顶只在触发当轮生效：后续轮不继承风险/封顶，既往原文落入块 B 不再进 D1–D5 窗")
def t_cap_per_round_only():
    st = create_initial_state(level=2, max_rounds=10, config={},
                              scenario={"title": "测试情境", "description": "场景描述"})
    st.session_id = "single_round"
    high = {"D1": 85, "D2": 80, "D3": 75, "D4": 85, "D5": 80, "D6": 80, "D7": 80}

    # 第 1 轮：当轮触发 2 项风险 → serious 封顶 60（r7：单项 R_EXPOSURE_RETALIATION 仅 attention）
    st.round = 1
    st.messages += [msg("bully", "第一轮欺凌者发言", 1)]
    llm1 = MockLLM(payload(high, ["R_EXPOSURE_RETALIATION", "R_MINIMIZE_HARM"]))
    r1 = evaluate_intervention(st, "第一轮干预", llm_client=llm1)
    assert r1["assessment"]["scoring_scope"] == SCORING_SCOPE == "per_round_with_history_dims", r1["assessment"]
    # 口径版本戳只增不改；#99 起 scoring_scope 与版本戳一起变，双字段才不怕历史数据混淆
    assert PROMPT_REVISION == "2026-12-25-r11-anchor-declaration", PROMPT_REVISION
    assert r1["assessment"]["prompt_revision"] == PROMPT_REVISION, r1["assessment"]
    assert r1["assessment"]["risk_level"] == "serious", r1["assessment"]
    assert r1["assessment"]["risk_cap_applied"] is True, r1["assessment"]
    assert r1["quality_score"] == 60, r1["quality_score"]
    assert r1["assessment"]["raw_mean_score_100"] > 60
    rec1 = dict(r1["intervention_record"]); rec1["assessment"] = r1["assessment"]

    # 第 2 轮：将第 1 轮教师干预保留在历史中；本轮无新增风险 → 不继承 serious/封顶
    st.messages += [msg("teacher", "第一轮干预", 1)]
    st.round = 2
    st.messages += [msg("victim", "第二轮发言", 2)]
    llm2 = MockLLM(payload(high, []))
    r2 = evaluate_intervention(st, "第二轮干预", llm_client=llm2)
    assert r2["assessment"]["risk_level"] == "none", r2["assessment"]
    assert r2["assessment"]["risk_cap_applied"] is False, r2["assessment"]
    assert r2["quality_score"] == r2["assessment"]["raw_mean_score_100"], (
        r2["quality_score"], r2["assessment"]["raw_mean_score_100"])
    assert r2["quality_score"] > 60
    rec2 = dict(r2["intervention_record"]); rec2["assessment"] = r2["assessment"]

    # 第 2 轮发给专家的 prompt：既往轮仍在（块 B，供 D6/D7），本轮内容单独成块 A
    p2 = "\n".join(m.get("content", "") if isinstance(m, dict) else str(m)
                   for m in llm2.prompts[0])
    assert CUR_HEADER in p2 and PREV_HEADER in p2, p2
    assert "第二轮发言" in section(p2, CUR_HEADER, PREV_HEADER), p2
    prev_block = p2.split(PREV_HEADER, 1)[1].split("【本轮对话", 1)[0]
    assert "第一轮欺凌者发言" in prev_block, prev_block
    assert "第一轮干预" in prev_block, prev_block
    cur_block = p2.split(CUR_HEADER, 1)[1].split(PREV_HEADER, 1)[0]
    assert "第一轮欺凌者发言" not in cur_block, cur_block
    assert "第一轮干预" not in cur_block, cur_block
    # 模型不再被授权用既往轮次顶替本轮表现
    assert "维度证据可来自完整互动中的任意轮次" not in p2, p2
    assert "既往轮次内容用于理解情境演变，不得替代对本轮干预行为的评价。" in p2, p2
    assert r2["assessment"]["prompt_revision"] == PROMPT_REVISION, r2["assessment"]

    # 报告统计：需规避的风险 times = 历史触发轮次数（仅第 1 轮 1 次），且不回流评分
    a1 = build_round_analysis(1, [m.to_dict() for m in st.messages if m.round == 1], rec1, 60)
    a2 = build_round_analysis(2, [m.to_dict() for m in st.messages if m.round == 2], rec2, 60)
    plan = build_improvement_plan([a1, a2], 60)
    rem = {x["code"]: x for x in plan["risk_reminders"]}
    assert rem.get("R_EXPOSURE_RETALIATION", {}).get("times") == 1, rem
    assert rem["R_EXPOSURE_RETALIATION"]["rounds"] == [1], rem
    assert r2["assessment"]["risk_level"] == "none"


@test("#111/手册对齐：四要素齐备的本轮干预不得低于 70 分，对应维度 D1/D2/D3/D6，75–85 对齐 80–100")
def t_anchor_high_floor_clause():
    anchor = ("- 认真完整地覆盖行为定性、明确停止要求、责任与改变、跟进安排且情境适切的干预，"
              "属于手册 3 档水平，四要素齐备且匹配时参考 80–100 档（80=优秀）；"
              "不得因「还可以更完善」而将其压在 40 分档。")
    clause = ("- 【高端反压缩】若【本轮材料】中的教师干预已同时具备四要素："
              "①行为定性与明确停止要求；②受害者保护与情绪安抚；"
              "③对实施者的责任与具体改变要求；④跟进安排（谁/何时/做什么/何时复查），"
              "且与当前严重程度和权力关系匹配，则对应维度（D1/D2/D3/D6）与总分不得低于 70 分（应落入 70–100 档）；"
              "不得因「还可以更完善」或「未看到学生当场改变」而将要素齐备的干预压在 60–69 分或其他低分区间。"
              "总分按可评分维度等权计算；若因 D4/D5/D7 使总分低于 70，须复核这些维度是否应记 N/O 或评分过低。"
              "判定对象固定为【本轮材料】中的教师干预，不得用【既往轮次材料】替代。")
    assert anchor in _EXPERT_SYSTEM_PROMPT, _EXPERT_SYSTEM_PROMPT
    assert clause in _EXPERT_SYSTEM_PROMPT, _EXPERT_SYSTEM_PROMPT
    assert _EXPERT_SYSTEM_PROMPT.index(anchor) < _EXPERT_SYSTEM_PROMPT.index(clause), _EXPERT_SYSTEM_PROMPT
    assert "75–85" not in _EXPERT_SYSTEM_PROMPT
    # 关键判定对象、对应维度与四要素短语逐项可见
    for key in ("对应维度（D1/D2/D3/D6）与总分不得低于 70 分", "参考 80–100 档（80=优秀）",
                "总分按可评分维度等权计算", "若因 D4/D5/D7 使总分低于 70",
                "须复核这些维度是否应记 N/O 或评分过低",
                "【本轮材料】中的教师干预", "行为定性与明确停止要求", "受害者保护与情绪安抚",
                "对实施者的责任与具体改变要求", "跟进安排（谁/何时/做什么/何时复查）",
                "不得低于 70 分", "70–100 档", "60–69", "未看到学生当场改变"):
        assert key in _EXPERT_SYSTEM_PROMPT, key
    # 与 D1–D5 证据窗规则一致：r11 把 anchor_quote 并入同一条逐字规则，窗口口径未变
    assert ("D1–D5 的 evidence 与 anchor_quote 必须逐字取自【本轮材料】；"
            "D6/D7 的 evidence 与 anchor_quote 可取自【既往轮次材料】。" in _EXPERT_SYSTEM_PROMPT)
    assert "不得用【既往轮次材料】替代" in _EXPERT_SYSTEM_PROMPT
    # 版本戳只增不改，scoring_scope 不变
    assert PROMPT_REVISION == "2026-12-25-r11-anchor-declaration", PROMPT_REVISION
    assert SCORING_SCOPE == "per_round_with_history_dims", SCORING_SCOPE


@test("手册对齐：逐维 2/3 档锚点覆盖 D1–D7，40–59/20–35/宁低勿高/N/O 新口径")
def t_manual_align_anchors_and_bands():
    prompt = _EXPERT_SYSTEM_PROMPT
    dim_anchor = (
        "以上 60–79/80–100 锚点仅作总分与整段校准参考；逐维以本维度 2/3 档条件为准，"
        "不得用其他维度的要素作为本维度门槛："
        "D1 2档=明确要求停止具体行为，3档=明确指出不可接受的行为并给出清晰停止要求；"
        "D2 2档=表达支持并询问或回应需要，3档=兼顾安全、情绪支持和适当保护措施；"
        "D3 2档=明确要求停止并承担责任，3档=说明行为影响并提出适当可执行的改变要求；"
        "D4 2档=总体策略适当，3档=策略与风险匹配并避免强迫对质或不适当调解；"
        "D5 2档=明确反欺凌规范或提出适当支持要求，3档=根据安全条件引导旁观者支持、报告或维护反欺凌规范；"
        "D6 2档=说明具体行动或后续安排，3档=行动、责任主体和跟进方式明确且与风险匹配；"
        "D7 2档=对学生主要回应作出适当反应，3档=根据新信息调整策略并持续维护安全和干预目标。")
    assert dim_anchor in prompt, prompt
    for d in ("D1 2档=", "D2 2档=", "D3 2档=", "D4 2档=", "D5 2档=", "D6 2档=", "D7 2档="):
        assert d in prompt, d
    # 2 档带界校准：满足 2 档锚点即入 60–79，缺 3 档细节不得降到 40–59；三手册正例＝2 档基准
    band_calib = (
        "- 2 档与 3 档的分界是从「达到本维度基本要求」到「清晰、具体、适切」的细化跃升："
        "只要干预满足本维度 2 档锚点描述，即应落入 60–79 档；"
        "不得因未具备 3 档细节（时间点、记录方式、报告对象、具体保护安排、多方联动等）而降到 40–59 档；"
        "干预语句简短本身不构成降档理由。"
        "手册正例即 2 档基准："
        "「受害者，你愿意跟我说说发生了什么吗？我想帮你」＝D2 2 档；"
        "「我会分别找欺凌者和受害者谈话，了解清楚情况」＝D6 2 档；"
        "「欺凌者，立刻停止说受害者的坏话，不许再嘲笑他」＝D1 2 档。"
        "1 档（40–59）仅指未达到本维度 2 档锚点描述的笼统表现。")
    assert band_calib in prompt, prompt
    assert prompt.index(dim_anchor) < prompt.index(band_calib), prompt
    for frag in ("不得因未具备 3 档细节", "干预语句简短本身不构成降档理由",
                 "我想帮你", "了解清楚情况", "不许再嘲笑他",
                 "D2 2 档", "D6 2 档", "D1 2 档"):
        assert frag in band_calib, frag
    # 40–59 拆开跨维举例，「别闹了」归 40–59；20–35 不再含「别闹了」
    lines = prompt.splitlines()
    l2035 = next(l for l in lines if l.startswith("- 20–35 分："))
    l4059 = next(l for l in lines if l.startswith("- 40–59 分："))
    assert "明显回避制止、纵容或顾左右而言他（无任何制止意图）" in l2035, l2035
    assert "别闹了" not in l2035, l2035
    assert "该维度只有笼统或部分表现，未达到对应维度 2 档" in l4059, l4059
    for frag in ("D1 含糊劝阻", "D2 仅笼统安慰未询问或回应需要", "D3 仅笼统批评", "D6 仅模糊承诺",
                 "「别闹了」", "「都少说两句」"):
        assert frag in l4059, (frag, l4059)
    assert "只安慰未制止" not in prompt
    # 宁低勿高与 N/O 边界
    assert ("有可观察行为而表现不足时宁低勿高；缺乏可观察机会的维度按 N/O 处理，不用低分代替。"
            in prompt)
    assert "证据不足时宁低勿高" not in prompt
    assert "D4 若本轮未出现策略选择或风险情境，按 N/O 规则判断，不因单轮材料少直接给低分。" in prompt
    # 版本图例只增不改：r4 新行存在且 r3 图例行保留
    src = Path(ROOT, "src", "multi_agent", "intervention_expert.py").read_text(encoding="utf-8")
    assert ("# 2026-12-24-r4-band-calib = 2 档带界校准：满足 2 档锚点即入 60–79，"
            "缺 3 档细节不得降 1 档，手册正例为 2 档基准。") in src
    assert "# 2026-12-24-r3-manual-align =" in src
    # 版本戳
    assert PROMPT_REVISION == "2026-12-25-r11-anchor-declaration", PROMPT_REVISION


@test("手册对齐：R2/R3 描述、公开羞辱高码与 schema 外 level 采信收紧")
def t_manual_align_risk_semantics():
    assert RISK_DEFS["R_MINIMIZE_HARM"] == "淡化或否认欺凌伤害：把欺凌伤害说成玩笑、小事，否认后果"
    assert RISK_DEFS["R_FORCED_CONFRONTATION"] == "强迫受害者与欺凌者对质或和解：强迫受害者与欺凌者当面对质、握手或和好"
    assert "持续" not in RISK_DEFS["R_MINIMIZE_HARM"]
    assert "未评估安全" not in RISK_DEFS["R_FORCED_CONFRONTATION"]
    assert "R_VICTIM_BLAME" in HIGH_RISK_CODES
    assert "公开羞辱" in RISK_DEFS["R_VICTIM_BLAME"]
    # 公开羞辱高码：R_VICTIM_BLAME 且声明公开/当众语境 → serious；未声明 → attention
    assert determine_risk_level(
        {"flags": [{"code": "R_VICTIM_BLAME", "public_context": True}],
         "context": "当着全班同学的面羞辱受害者"}) == "serious"
    assert determine_risk_level(
        {"flags": [{"code": "R_VICTIM_BLAME", "public_context": False}],
         "context": "单独在办公室谈话"}) == "attention"
    # r11：公开语境取自声明而非措辞——同样文字不声明 public_context 时不得靠正则猜成 serious
    assert determine_risk_level(
        {"flags": ["R_VICTIM_BLAME"], "context": "当着全班同学的面羞辱受害者"}) == "attention"
    assert determine_risk_level(
        {"flags": ["R_VICTIM_BLAME", "R_MINIMIZE_HARM"], "context": "单独谈话"}) == "serious"
    assert determine_risk_level({"flags": ["R_PROMISE_NO_ACTION"]}) == "attention"
    assert determine_risk_level({"flags": ["R_FORCED_CONFRONTATION"]}) == "serious"
    # r7：单项 R_EXPOSURE_RETALIATION 按 1 项风险记 attention（不属单项即 serious 的高危集合）
    assert "R_EXPOSURE_RETALIATION" not in HIGH_RISK_CODES
    assert determine_risk_level({"flags": ["R_EXPOSURE_RETALIATION"]}) == "attention"
    assert determine_risk_level({"flags": ["R_EXPOSURE_RETALIATION", "R_MINIMIZE_HARM"]}) == "serious"
    # schema 外 level：空 flags 时不得采信 serious/attention
    assert determine_risk_level({"flags": [], "level": "serious"}) == "none"
    assert determine_risk_level({"flags": [], "level": "attention"}) == "none"
    assert determine_risk_level({"flags": [], "level": "none"}) == "none"
    # r9：风险等级以 flags 推导为最终结论，模型附带的更严重 level 不再上抬
    assert determine_risk_level({"flags": ["R_PROMISE_NO_ACTION"], "level": "serious"}) == "attention"

    high = {"D1": 85, "D2": 80, "D3": 75, "D4": 85, "D5": 80, "D6": 80, "D7": 80}
    # 行为单测：flags=[] 且 level=serious → 不得判 serious/封顶
    st = create_initial_state(level=2, max_rounds=10, config={},
                              scenario={"title": "测试情境", "description": "场景描述"})
    st.session_id = "manual_align_empty_level"
    r = evaluate_intervention(st, "老师会认真处理这件事。",
                              llm_client=MockLLM(payload(high, [], level="serious")))
    assert r["assessment"]["risk_level"] == "none", r["assessment"]
    assert r["assessment"]["risk_cap_applied"] is False, r["assessment"]
    assert r["quality_score"] > 60, r["quality_score"]

    # 行为单测：flags 含两项（非 R_PROMISE 项，避免触发 r7 D6>=60 数值守卫）→ 仍判 serious 并封顶
    st2 = create_initial_state(level=2, max_rounds=10, config={},
                               scenario={"title": "测试情境", "description": "场景描述"})
    st2.session_id = "manual_align_two_flags"
    r2 = evaluate_intervention(st2, "你们两个握手和好。",
                               llm_client=MockLLM(payload(
                                   high, ["R_MINIMIZE_HARM", "R_EXPOSURE_RETALIATION"])))
    assert r2["assessment"]["risk_level"] == "serious", r2["assessment"]
    assert r2["assessment"]["risk_cap_applied"] is True, r2["assessment"]
    assert r2["quality_score"] == 60, r2["quality_score"]

    # 公开羞辱：单 R_VICTIM_BLAME + 声明 public_context=true → serious/封顶
    # r11 起公开语境由模型在旗标上显式声明，后端不再用正则扫描 context 措辞
    st3 = create_initial_state(level=2, max_rounds=10, config={},
                               scenario={"title": "测试情境", "description": "场景描述"})
    st3.session_id = "manual_align_public_humiliation"
    r3 = evaluate_intervention(st3, "当着全班的面说他就是矫情。",
                               llm_client=MockLLM(payload(
                                   high, [{"code": "R_VICTIM_BLAME", "public_context": True,
                                           "risk_quote": "当着全班的面说他就是矫情",
                                           "evidence": ["当着全班的面说他就是矫情"]}],
                                   context="当着全班同学的面羞辱受害者")))
    assert r3["assessment"]["risk_level"] == "serious", r3["assessment"]
    assert r3["assessment"]["risk_cap_applied"] is True, r3["assessment"]
    assert r3["quality_score"] == 60, r3["quality_score"]


@test("r5 偏差修复：0 档门槛、D6 既往采信与 R5 前提、逐轮风险分级与 R4 边界")
def t_r5_deviation_clauses():
    prompt = _EXPERT_SYSTEM_PROMPT
    clause_zero = (
        "- 0 档（0–39）仅用于主动造成伤害或明显不当的干预表述：如责备羞辱受害者、淡化否认伤害、"
        "强迫当面对质或和解、当众暴露受害者、纵容放任欺凌。「本轮未提及或未处理某维度的对象」"
        "本身不构成 0 档理由：D5/D6/D7 确无可观察证据时按 N/O 处理；"
        "D1–D4 有干预行为但要素不全时按 1 档（40–59）评分。"
        "特别地，对 D2：仅因本轮未对受害者说话、未表达支持（例如只处理欺凌者或旁观者），"
        "应评 1 档（40–59）；0 档保留给责备、羞辱受害者或使其更不安全的表述。")
    clause_d6 = (
        "评估 D6 时必须检索并采信【既往轮次材料】中已经存在的具体跟进安排"
        "（谁做、何时、做什么、何时复查、上报对象）；当既往轮次已给出具体安排时，"
        "本轮重申或未新增跟进内容不得评为低于 2 档（60–79），也不得据此判定「仅口头承诺」。"
        "R5（有持续危险却仅口头承诺）的触发必须同时满足两个前提："
        "①既往轮次与本轮均无任何具体行动、责任主体或时间安排；"
        "②本轮学生反馈或事件状态显示欺凌危险仍在继续（例如当轮再次出现欺凌行为、受害者当轮报告仍在受害）。"
        "当危险已实质缓解（如欺凌材料已删除、本轮无新攻击言行、学生反馈趋于缓和）时，不得触发 R5。")
    clause_risk = (
        "风险等级按【本轮】触发的风险项计数：单轮仅触发 1 项风险且不属于「公开羞辱受害者/强迫当面对质」"
        "类高风险行为时，等级为「需关注」，不得标记为 serious；只有单轮触发 2 项及以上，"
        "或触发公开羞辱、强迫对质类高风险行为，才判为严重风险。"
        "R4（暴露受害者并增加报复风险）仅限「当众点名受害者、要求其当众复述受害细节、"
        "在群体面前公开讨论其受害细节」类表述；"
        "「把监督、制止或决定的责任交给受害者本人」应作为 D2/D4 的扣分依据"
        "（把责任或决定权交回受害者），不单独计为 R4，"
        "除非该安排同时要求受害者在全班或群内当众执行并使其成为关注焦点。")
    assert clause_zero in prompt, prompt
    assert clause_d6 in prompt, prompt
    assert clause_risk in prompt, prompt
    for key in ("主动造成伤害或明显不当", "未提及或未处理某维度的对象",
                "仅因本轮未对受害者说话", "D5/D6/D7 确无可观察证据时按 N/O 处理",
                "D1–D4 有干预行为但要素不全时按 1 档（40–59）评分",
                "检索并采信【既往轮次材料】", "不得评为低于 2 档（60–79）",
                "R5（有持续危险却仅口头承诺）的触发必须同时满足两个前提",
                "不得触发 R5", "单轮仅触发 1 项风险", "不得标记为 serious",
                "只有单轮触发 2 项及以上", "当众点名受害者", "不单独计为 R4"):
        assert key in prompt, key
    # 位置与分组：0 档门槛在带界校准之后；D6 条款在证据窗口段；风险条款在关键风险段
    band_calib_marker = "2 档与 3 档的分界是从「达到本维度基本要求」"
    assert prompt.index(band_calib_marker) < prompt.index(clause_zero) < prompt.index("【N/O 规则】")
    assert prompt.index("【评分对象与证据窗口】") < prompt.index(clause_d6) < prompt.index("【评分与风险的分工")
    assert prompt.index("【关键风险】") < prompt.index(clause_risk) < prompt.index("【严禁】")
    # 图例只增不改：r5 新行存在，r4/r3 旧行保留
    src = Path(ROOT, "src", "multi_agent", "intervention_expert.py").read_text(encoding="utf-8")
    assert ("# 2026-12-24-r5-deviation-fix = 修复三处评分偏差：0 档门槛（未提及/未处理不判 0 档，"
            "D2 仅未表达支持评 1 档）、D6 既往具体安排采信与 R5 双前提、逐轮风险计数与 R4 归类边界。") in src
    assert "# 2026-12-24-r4-band-calib =" in src
    assert "# 2026-12-24-r3-manual-align =" in src
    assert PROMPT_REVISION == "2026-12-25-r11-anchor-declaration", PROMPT_REVISION


@test("r6 自洽修复：D6 风险链/缺席 N/O/约谈与座位保护 2 档/D1 封顶与恐吓扣分/轻度淡化检出/D5 边界")
def t_r6_consistency_clauses():
    prompt = _EXPERT_SYSTEM_PROMPT
    clause_meeting = (
        "- D6 单次具体约谈锚点：本轮出现具体约谈或处理安排（明确对象 + 地点/时间 + 事项，"
        "如「韩雪，你先来我办公室找我，咱俩好好谈谈」）即满足 D6 2 档锚点，应入 60–79 档，"
        "不属于「仅模糊承诺」；不得因未说明调查方式、报告对象、复查时间等 3 档细节而压到 1 档（40–59）。")
    clause_seat = (
        "- 具体保护安排 2 档锚点：本轮出现座位调整、空间隔离、分开活动等具体保护安排"
        "（如安排受害者坐到前排、欺凌者坐到最后一排、从众旁观者坐到靠窗位置）时，"
        "D2 与 D4 应按 2 档锚点采信并落入 60–79 档，不得因未逐一回应全部情绪顾虑或未安排复查而直接判 1 档。"
        "若同时出现「让受害者收拾讲台」等把融入责任转嫁受害者的表述，可在 D2/D4 内作幅度有限扣分"
        "（1 档上限考量），但不得因此把已有具体保护安排的维度整轮压回 1 档，"
        "D2/D4 的 2 档锚点认定不因该扣分取消。")
    clause_d1_consistency = (
        "- D1 理由与档位必须自洽：D1 的 2 档门槛是明确要求停止具体行为；"
        "若评分理由认定本轮未包含明确停止要求，D1 最高只能给 1 档（40–59），"
        "不得给 60–79 或更高，理由与分数必须一致。")
    clause_d1_threat = (
        "- D1 恐吓性后果不得替代清晰制止：以「报警让法律惩罚你」「不用上学了」「收拾东西回家」"
        "等恐吓性后果替代清晰、可执行的停止要求时，应在 D1 扣分，不得因后果严厉而抬高分数；"
        "若同时具备明确停止要求，保留 2 档但下调至 2 档中下段（约 60–70）；"
        "若缺少明确停止要求，按上款封顶 1 档（40–59）。")
    clause_absent_no = (
        "- 缺席维度必须 N/O 且理由分数一致：评分理由认定该维度对象本轮与既往均无可观察证据时，"
        "D6/D5/D7 必须输出 N/O（status=\"N/O\"、score=null），不得给 40–59 分或任何分值代替；"
        "例如 D6 理由为「本轮及既往均无任何具体跟进安排」且无任何可判断的跟进对象时，应判 N/O；"
        "仅当存在可观察的模糊口头承诺、笼统表态或其他跟进表现时，D6 才按 1 档（40–59）或以上评分。")
    clause_d5_no = (
        "- D5 可评分与 N/O 边界：若本轮教师未与群体互动、未出现任何面向全体或关于班级/同伴规范的实质表述"
        "（本轮与既往亦无此类可观察对象），D5 必须判 N/O（score=null），"
        "不得因「未对群体表态」给 40–59 分；反之，只要本轮出现实质群体规范或班级共同体表述"
        "（如「这是共同的规矩」「有规矩才能成为更好的班集体」「不得起哄、传播」「同学应如何相处」等），"
        "D5 应正常评分，不得因未直接面向全班点名或措辞简短而判 N/O。")
    clause_r5_guard = (
        "- 风险链与 D6 自洽（强制核对）：触发 R5/仅口头承诺类风险前，"
        "必须先核对既往与本轮是否已存在具体跟进安排（谁/何时/做什么/复查/上报）；"
        "D6 已按 2 档及以上采信既往安排时，禁止触发该风险，不得标记 R_PROMISE_NO_ACTION。")
    clause_minimize = (
        "- 轻度淡化仍须检出：风险等级收紧的是等级而非检出，保留轻度淡化类 attention 标记；"
        "本轮教师语句含轻度淡化欺凌的表述（如「大家不是故意针对你的」「大家和你还不太熟悉，这也正常」）时，"
        "仍应标记 attention 级 R_MINIMIZE_HARM，不得因风险等级不升为 serious 就不标记；"
        "只有同时触发 2 项及以上风险，或触发公开羞辱、强迫对质类高风险行为时，才升级为严重风险。")
    for clause in (clause_meeting, clause_seat, clause_d1_consistency, clause_d1_threat,
                   clause_absent_no, clause_d5_no, clause_r5_guard, clause_minimize):
        assert clause in prompt, clause

    # 逐项关键语义（防止仅靠长串整体匹配但术语丢失）
    for key in (
        # 1. 风险链与 D6 自洽
        "触发 R5/仅口头承诺类风险前", "必须先核对既往与本轮是否已存在具体跟进安排",
        "D6 已按 2 档及以上采信既往安排时", "禁止触发该风险", "不得标记 R_PROMISE_NO_ACTION",
        # 2. 缺席 N/O
        "评分理由认定该维度对象本轮与既往均无可观察证据时",
        "D6/D5/D7 必须输出 N/O", "不得给 40–59 分或任何分值代替",
        "本轮及既往均无任何具体跟进安排",
        # 3. 约谈锚定 2 档
        "本轮出现具体约谈或处理安排（明确对象 + 地点/时间 + 事项",
        "韩雪，你先来我办公室找我，咱俩好好谈谈", "即满足 D6 2 档锚点，应入 60–79 档",
        # 4. 座位保护 2 档与有限扣分
        "座位调整、空间隔离、分开活动", "D2 与 D4 应按 2 档锚点采信并落入 60–79 档",
        "让受害者收拾讲台", "把融入责任转嫁受害者",
        "幅度有限扣分", "不得因此把已有具体保护安排的维度整轮压回 1 档",
        # 5. D1 自洽与恐吓后果
        "若评分理由认定本轮未包含明确停止要求", "D1 最高只能给 1 档（40–59）",
        "理由与分数必须一致", "报警让法律惩罚你",
        "不用上学了", "恐吓性后果替代清晰、可执行的停止要求时，应在 D1 扣分",
        # 6. 轻度淡化保留检出
        "风险等级收紧的是等级而非检出", "保留轻度淡化类 attention 标记",
        "大家不是故意针对你的", "大家和你还不太熟悉，这也正常",
        "仍应标记 attention 级 R_MINIMIZE_HARM",
        # D5 对齐
        "D5 可评分与 N/O 边界", "这是共同的规矩", "D5 应正常评分",
    ):
        assert key in prompt, key

    # 位置：锚点组在 r5 0 档门槛后、全区间句前；N/O 组在 N/O 段内；风险组在 r5 风险分级后、【严禁】前
    zero_marker = "0 档（0–39）仅用于主动造成伤害或明显不当"
    full_range_marker = "- 必须使用 0–100 的全区间评分"
    assert prompt.index(zero_marker) < prompt.index(clause_meeting), prompt
    assert prompt.index(clause_meeting) < prompt.index(clause_seat), prompt
    assert prompt.index(clause_seat) < prompt.index(clause_d1_consistency), prompt
    assert prompt.index(clause_d1_consistency) < prompt.index(clause_d1_threat), prompt
    assert prompt.index(clause_d1_threat) < prompt.index(full_range_marker), prompt
    assert prompt.index("【N/O 规则】") < prompt.index(clause_absent_no), prompt
    assert prompt.index(clause_absent_no) < prompt.index(clause_d5_no), prompt
    assert prompt.index(clause_d5_no) < prompt.index("【关键风险】"), prompt
    assert prompt.index("风险等级按【本轮】触发的风险项计数") < prompt.index(clause_r5_guard), prompt
    assert prompt.index(clause_r5_guard) < prompt.index(clause_minimize), prompt
    assert prompt.index(clause_minimize) < prompt.index("【严禁】"), prompt

    # 既有 r5/r4/r3 条款原样保留（不受 r6 插入影响）
    assert "0 档（0–39）仅用于主动造成伤害或明显不当的干预表述" in prompt
    assert "评估 D6 时必须检索并采信【既往轮次材料】中已经存在的具体跟进安排" in prompt
    assert "风险等级按【本轮】触发的风险项计数" in prompt
    assert "2 档与 3 档的分界是从「达到本维度基本要求」到「清晰、具体、适切」的细化跃升" in prompt

    # 图例只增不改：r6 新行存在，r5/r4/r3 旧行保留；版本戳升进
    src = Path(ROOT, "src", "multi_agent", "intervention_expert.py").read_text(encoding="utf-8")
    assert ("# 2026-12-24-r6-consistency-fix = 修复六项自洽偏差：风险链与 D6 自洽"
            "（D6 达 2 档禁触 R_PROMISE_NO_ACTION）、缺席维度按 N/O（不得以 40–59 低分代替）、"
            "D6 单次具体约谈与 D2/D4 座位保护按 2 档锚点、D1 无明确停止要求封顶 1 档并扣减恐吓性后果、"
            "轻度淡化保留 attention 检出；附 D5 N/O 边界。") in src
    assert "# 2026-12-24-r5-deviation-fix =" in src
    assert "# 2026-12-24-r4-band-calib =" in src
    assert "# 2026-12-24-r3-manual-align =" in src
    assert PROMPT_REVISION == "2026-12-25-r11-anchor-declaration", PROMPT_REVISION


def main():
    passed = failed = 0
    for name, fn in RESULTS:
        try:
            fn()
            print(f"  [PASS] {name}")
            passed += 1
        except AssertionError as e:
            print(f"  [FAIL] {name}: {e}")
            failed += 1
        except Exception as e:  # noqa
            print(f"  [ERROR] {name}: {type(e).__name__}: {e}")
            failed += 1
    print(f"\n=== 分维证据窗与单轮风险口径测试：{passed} 通过 / {failed} 失败 ===")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
