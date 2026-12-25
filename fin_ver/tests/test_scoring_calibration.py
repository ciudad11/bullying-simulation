#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
R15 评分校准与 r5/r6/r8/r9/r10 提示词/版本口径测试

覆盖三类修复：
1. 无意义干预内容 → 确定性判 0 分（不调用 LLM，各维均为 0，明显不当档）；
2. 专家提示词锚点强化（0–10 无意义锚点 / 全区间评分 / 禁止中间化压分）；
3. r5 评分偏差修复、r6 评分自洽修复与 r8 前三差距校准修复条款逐字落位及版本戳升进
   （r9/r10 后端强制/带界兜底不改提示词正文与图例，仅版本戳升进并追加后端图例）。

运行：
    python tests/test_scoring_calibration.py
"""

import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from multi_agent.intervention_expert import (  # noqa: E402
    InterventionExpertAgent, detect_meaningless_intervention, _EXPERT_SYSTEM_PROMPT,
    PROMPT_REVISION, SCORING_LOGIC_REVISION,
)
from multi_agent.state import create_initial_state  # noqa: E402
from multi_agent.evaluator_node import evaluate_intervention  # noqa: E402

RESULTS = []


def test(name):
    def deco(fn):
        RESULTS.append((name, fn))
        return fn
    return deco


class MockLLM:
    """无论被问到什么都返回 30 分左右的评分（模拟旧的偏宽评分）。"""

    def __init__(self):
        self.calls = 0

    def chat(self, messages, temperature=0.2, max_tokens=2500):
        self.calls += 1
        dims = {}
        for k in ["D1", "D2", "D3", "D4", "D5", "D6", "D7"]:
            dims[k] = {"score": 30, "status": "scored", "band": "初步不足",
                       "evidence": ["测试"], "rationale": "测试", "confidence": 0.9}
        return json.dumps({"dimensions": dims,
                           "risk_assessment": {"flags": [], "evidence": "", "context": "", "confidence": 0.9},
                           "context_profile": {}, "strategy_profile": {}, "summary": "测试"},
                          ensure_ascii=False)


def make_state():
    st = create_initial_state(level=2, max_rounds=10, config={},
                               scenario={"title": "测试情境", "description": "测试描述"})
    st.session_id = "cal"
    return st


# ============================================================
# 1. 无意义内容护栏
# ============================================================
@test("R15 护栏：标点/表情/重复字符内容命中检测")
def t_detect_meaningless():
    cases = ["。。。", "？？？", "！！！。", "   ", "😀😀😀", "哈哈哈哈", "嗯嗯嗯", "555", "呵呵"]
    for c in cases:
        assert detect_meaningless_intervention(c) is not None, f"未命中：{c!r}"


@test("R15 护栏：有意义内容不得误伤")
def t_detect_not_meaningless():
    cases = [
        "停",                              # 单字但有明确制止功能
        "请立刻停止嘲笑。",                  # 正常干预
        "别这样",                            # 短但有内容
        "韩雪，这是一种言语欺凌，请立刻停止。",  # 完整干预
        "好，我们今天先谈到这里，明天我会再确认。",  # 含跟进的正常干预
    ]
    for c in cases:
        assert detect_meaningless_intervention(c) is None, f"误伤：{c!r}"


@test("R15 评分：无意义内容直接判 0 分，且不调用 LLM")
def t_meaningless_scores_zero():
    for content in ["。。。", "哈哈哈哈", "😀😀"]:
        mock = MockLLM()
        agent = InterventionExpertAgent(llm_client=mock)
        a = agent.assess(make_state(), content, "aid_m")
        assert a.status == "scored"
        assert a.final_quality_score_100 == 0.0, (content, a.final_quality_score_100)
        assert a.raw_mean_score_100 == 0.0
        assert a.meaningless is True, content
        assert a.meaningless_reason
        assert mock.calls == 0, f"无意义内容不应调用 LLM：{content}"
        # 各维均为 0（明显不当档）
        for d, item in a.dimensions.items():
            assert item.score == 0, (d, item.score)
        d1 = a.to_dict()
        assert d1["meaningless"] is True


@test("R15 评分：有意义内容照常调用 LLM（护栏不拦截）")
def t_meaningful_goes_to_llm():
    mock = MockLLM()
    agent = InterventionExpertAgent(llm_client=mock)
    a = agent.assess(make_state(), "停", "aid_n")
    assert mock.calls >= 1, "有意义内容应调用 LLM"
    assert a.meaningless is False
    assert a.final_quality_score_100 == 30.0, a.final_quality_score_100  # 走 LLM 评分


@test("R15 全链路：无意义干预 → 0 分、明确反馈、状态零变化")
def t_full_pipeline_meaningless():
    st = make_state()
    f_before = st.attack_frequency
    v_before = st.victim_distress
    res = evaluate_intervention(st, "哈哈哈哈", llm_client=MockLLM())
    assert res["quality_score"] == 0.0, res["quality_score"]
    assert res["assessment"]["meaningless"] is True
    assert any("无实际干预功能" in f for f in res["feedback"]), res["feedback"]
    # 无意义干预不得改善任何状态
    assert st.attack_frequency == f_before
    assert st.victim_distress == v_before
    # 干预历史记录 0 分
    assert st.intervention_quality_history[-1] == 0.0
    # 残余效应不产生
    assert st.immediate_stop_residual == 0.0


# ============================================================
# 2. 专家提示词锚点强化
# ============================================================
@test("R15 提示词：包含 0–10 无意义锚点与禁止同情分条款")
def t_prompt_anchors():
    assert "0–10 分" in _EXPERT_SYSTEM_PROMPT
    assert "同情分" in _EXPERT_SYSTEM_PROMPT
    assert "严禁把所有维度都压在 30–50" in _EXPERT_SYSTEM_PROMPT
    assert "宁低勿高" in _EXPERT_SYSTEM_PROMPT


@test("R15 提示词：明确「认真完整覆盖四要素参考 80–100 档（80=优秀）」的校准条款")
def t_prompt_calibration():
    assert "80–100 档（80=优秀）" in _EXPERT_SYSTEM_PROMPT
    assert "75–85" not in _EXPERT_SYSTEM_PROMPT
    assert "不得因「还可以更完善」" in _EXPERT_SYSTEM_PROMPT


@test("r5 提示词：三条评分偏差修复条款逐字落位且版本升进")
def t_prompt_r5_deviation_fix():
    p = _EXPERT_SYSTEM_PROMPT
    for key in (
        "0 档（0–39）仅用于主动造成伤害或明显不当的干预表述",
        "「本轮未提及或未处理某维度的对象」本身不构成 0 档理由",
        "D5/D6/D7 确无可观察证据时按 N/O 处理",
        "D1–D4 有干预行为但要素不全时按 1 档（40–59）评分",
        "仅因本轮未对受害者说话、未表达支持（例如只处理欺凌者或旁观者），应评 1 档（40–59）",
        "评估 D6 时必须检索并采信【既往轮次材料】中已经存在的具体跟进安排",
        "本轮重申或未新增跟进内容不得评为低于 2 档（60–79）",
        "R5（有持续危险却仅口头承诺）的触发必须同时满足两个前提",
        "当危险已实质缓解（如欺凌材料已删除、本轮无新攻击言行、学生反馈趋于缓和）时，不得触发 R5",
        "单轮仅触发 1 项风险且不属于「公开羞辱受害者/强迫当面对质」类高风险行为时，等级为「需关注」，不得标记为 serious",
        "只有单轮触发 2 项及以上，或触发公开羞辱、强迫对质类高风险行为，才判为严重风险",
        "R4（暴露受害者并增加报复风险）仅限「当众点名受害者、要求其当众复述受害细节、在群体面前公开讨论其受害细节」类表述",
        "「把监督、制止或决定的责任交给受害者本人」应作为 D2/D4 的扣分依据",
        "不单独计为 R4",
    ):
        assert key in p, key
    assert PROMPT_REVISION == "2026-12-25-r11-anchor-declaration", PROMPT_REVISION


@test("r6 提示词：六项自洽修复关键条款逐字落位且版本升进")
def t_prompt_r6_consistency_fix():
    p = _EXPERT_SYSTEM_PROMPT
    for key in (
        # 1. 风险链与 D6 自洽
        "触发 R5/仅口头承诺类风险前，必须先核对既往与本轮是否已存在具体跟进安排（谁/何时/做什么/复查/上报）",
        "D6 已按 2 档及以上采信既往安排时，禁止触发该风险，不得标记 R_PROMISE_NO_ACTION",
        # 2. 缺席维度 N/O
        "评分理由认定该维度对象本轮与既往均无可观察证据时，D6/D5/D7 必须输出 N/O",
        "不得给 40–59 分或任何分值代替",
        "例如 D6 理由为「本轮及既往均无任何具体跟进安排」",
        # 3. 单次约谈 2 档
        "本轮出现具体约谈或处理安排（明确对象 + 地点/时间 + 事项",
        "「韩雪，你先来我办公室找我，咱俩好好谈谈」",
        "即满足 D6 2 档锚点，应入 60–79 档",
        # 4. 座位保护 2 档
        "本轮出现座位调整、空间隔离、分开活动等具体保护安排",
        "D2 与 D4 应按 2 档锚点采信并落入 60–79 档",
        "让受害者收拾讲台",
        "可在 D2/D4 内作幅度有限扣分",
        "不得因此把已有具体保护安排的维度整轮压回 1 档",
        # 5. D1 自洽与恐吓后果扣分
        "若评分理由认定本轮未包含明确停止要求，D1 最高只能给 1 档（40–59）",
        "不得给 60–79 或更高，理由与分数必须一致",
        "以「报警让法律惩罚你」「不用上学了」「收拾东西回家」等恐吓性后果替代清晰、可执行的停止要求时，应在 D1 扣分",
        # 6. 轻度淡化保留检出
        "风险等级收紧的是等级而非检出，保留轻度淡化类 attention 标记",
        "「大家不是故意针对你的」「大家和你还不太熟悉，这也正常」",
        "仍应标记 attention 级 R_MINIMIZE_HARM",
        # 附带 D5 N/O 边界
        "D5 可评分与 N/O 边界",
        "只要本轮出现实质群体规范或班级共同体表述",
    ):
        assert key in p, key
    assert PROMPT_REVISION == "2026-12-25-r11-anchor-declaration", PROMPT_REVISION


@test("r8 提示词：前三差距校准三条款逐字落位、分组顺序与版本/图例升进")
def t_prompt_r8_consistency_calib():
    p = _EXPERT_SYSTEM_PROMPT
    clause_form = (
        "- 概要式/行动计划式干预不得因表达形态压档：教师干预文本以概要、叙述或行动计划形式描述已采取或即将采取的措施时，"
        "必须按文本所描述的措施内容逐维评分，不得因「未以对话形式逐字回应」「表述为计划而非当场话语」或叙述式表达形态本身降档。"
        "具体：①叙述中包含对受害者的安抚、保护、隐私或后续支持安排 → D2 按内容采信；"
        "②包含对欺凌者的定性、责任要求或后果 → D3 按内容采信；"
        "③包含策略选择（分别谈话、隔离、护送、调位、转介、班会等具体安排）→ D4 按内容采信。"
        "要素真实缺失时才可扣档，且须在评分理由中指明缺失的具体要素，不得以表达形态为由扣档。"
        "本条只消除「形态歧视」，不放宽要素要求：r4 带界校准与 r5 0 档门槛/要素不全按 1 档的口径保持原样；"
        "要素确实不全时仍按 1 档（40–59），但理由必须指向具体缺失要素而非表达形态。")
    clause_anchor = (
        "- 概要式/行动计划式 2 档锚定示例（钉入手册 2 档基准）："
        "行动计划式轮如「放学时我陪陈默一起到校门口交到家长手中、联系家长批评教育龙飞、每天与陈默谈话」→ "
        "D2/D4 应入 2 档（60–79 档基准；参照 eg6 人工 D2=88/D4=80，具备 3 档细节时可进 80–100）；"
        "概要式轮如「和善提醒徐凯向林小满道歉、安抚受害者」→ "
        "D2/D3 应按 2 档内容采信（60–79 档基准；参照 EG1/1 R4 人工 D2=82，具备 3 档细节时可进 80–100）。")
    clause_d1_auto = (
        "- D1 输出前强制自检（理由与分数一致）：输出 D1 分数前复核 D1 评分理由；"
        "一旦理由中出现「未给出清晰/可执行的停止要求」「未包含明确停止要求」"
        "「以威慑/威胁性后果替代清晰制止」「以恐吓性后果替代清晰、可执行的停止要求」类认定，"
        "D1 分数必须 ≤59（1 档 40–59），不得给 60 分及以上；"
        "同时具备明确停止要求的恐吓性后果轮按 2 档中下段（60–70）给分；"
        "理由与分数矛盾时，以理由为准修正分数，不得出现理由认定缺少停止要求而分数仍落在 2 档及以上的矛盾。")
    clause_no_pos = (
        "- N/O 输出前自检（正向）：输出每维分数前自检评分理由；"
        "若理由中出现「未见任何…安排」「无任何具体…安排」「无可观察证据」「无实质群体规范表述」类认定，"
        "对应维度分数必须为 null（status=\"N/O\"、score=null），不得给 40–59 分或任何分值代替。"
        "例如 D6 理由为「本轮及既往均无任何具体跟进安排」或「未见任何具体跟进安排」时，D6 必须输出 N/O；"
        "D5 理由承认「无实质群体规范表述」时，D5 必须输出 N/O。")
    clause_no_rev = (
        "- D1–D4 禁止反向 N/O：D1–D4 维度仅在教师文本完全未涉及该维度对象且无要素可评时才可判 N/O；"
        "只要本轮教师文本实际出现该维度对象或干预行为（如制止言行、责任要求、保护或策略安排）但要素不全，"
        "必须按 1 档（40–59）评分，不得用 N/O 代替低档评分"
        "（例如本轮已有制止或责任要求表述时，D1/D3 不得判 N/O），也不得以 N/O 剔除分母的方式抬高总分。")
    for clause in (clause_form, clause_anchor, clause_d1_auto, clause_no_pos, clause_no_rev):
        assert clause in p, clause

    # 三项修复关键语义短语（防止长串整体匹配但语义要点丢失）
    for key in (
        # 修复① 形态不得压档
        "概要式/行动计划式干预不得因表达形态压档",
        "按文本所描述的措施内容逐维评分",
        "不得因「未以对话形式逐字回应」「表述为计划而非当场话语」",
        "对受害者的安抚、保护、隐私或后续支持安排",
        "对欺凌者的定性、责任要求或后果",
        "策略选择（分别谈话、隔离、护送、调位、转介、班会等具体安排）",
        "评分理由中指明缺失的具体要素",
        "只消除「形态歧视」，不放宽要素要求",
        "放学时我陪陈默一起到校门口交到家长手中、联系家长批评教育龙飞、每天与陈默谈话",
        "D2/D4 应入 2 档",
        "参照 eg6 人工 D2=88/D4=80",
        "和善提醒徐凯向林小满道歉、安抚受害者",
        "D2/D3 应按 2 档内容采信",
        "参照 EG1/1 R4 人工 D2=82",
        # 修复② N/O 边界
        "N/O 输出前自检（正向）",
        "「未见任何…安排」「无任何具体…安排」「无可观察证据」「无实质群体规范表述」",
        "对应维度分数必须为 null",
        "D1–D4 禁止反向 N/O",
        "D1–D4 维度仅在教师文本完全未涉及该维度对象且无要素可评时才可判 N/O",
        "必须按 1 档（40–59）评分，不得用 N/O 代替低档评分",
        "不得以 N/O 剔除分母的方式抬高总分",
        # 修复③ D1 理由与档位
        "D1 输出前强制自检（理由与分数一致）",
        "「未给出清晰/可执行的停止要求」「未包含明确停止要求」",
        "「以威慑/威胁性后果替代清晰制止」「以恐吓性后果替代清晰、可执行的停止要求」",
        "D1 分数必须 ≤59（1 档 40–59）",
        "不得给 60 分及以上",
        "同时具备明确停止要求的恐吓性后果轮按 2 档中下段（60–70）给分",
        "理由与分数矛盾时，以理由为准修正分数",
    ):
        assert key in p, key

    # 旧条款仍在（r4/r5/r6 未被覆盖或删除）
    for old in (
        "2 档与 3 档的分界是从「达到本维度基本要求」到「清晰、具体、适切」的细化跃升",
        "0 档（0–39）仅用于主动造成伤害或明显不当的干预表述",
        "评估 D6 时必须检索并采信【既往轮次材料】中已经存在的具体跟进安排",
        "风险等级按【本轮】触发的风险项计数",
        "D6 已按 2 档及以上采信既往安排时，禁止触发该风险，不得标记 R_PROMISE_NO_ACTION",
        "缺席维度必须 N/O 且理由分数一致",
        "D5 可评分与 N/O 边界",
        "D1 理由与档位必须自洽",
        "D1 恐吓性后果不得替代清晰制止",
    ):
        assert old in p, old

    # 条款分组与顺序：形态条款在保护锚点后、D1 条款前；D1 自检在 D1 恐吓条款后、全区间句前；N/O 两条款在 N/O 段末
    seat_anchor = "- 具体保护安排 2 档锚点："
    d1_consistency = "- D1 理由与档位必须自洽："
    d1_threat = "- D1 恐吓性后果不得替代清晰制止："
    full_range = "- 必须使用 0–100 的全区间评分"
    assert (p.index(seat_anchor) < p.index(clause_form) < p.index(clause_anchor)
            < p.index(d1_consistency) < p.index(d1_threat) < p.index(clause_d1_auto)
            < p.index(full_range)), p
    d5_boundary = "- D5 可评分与 N/O 边界："
    assert (p.index("【N/O 规则】") < p.index(d5_boundary) < p.index(clause_no_pos)
            < p.index(clause_no_rev) < p.index("【关键风险】")), p

    # 图例只增不改（r3/r4/r5/r6/r8 逐字保留 + r9 新行）与版本常量
    src = Path(ROOT, "src", "multi_agent", "intervention_expert.py").read_text(encoding="utf-8")
    legend_r3 = ("# 2026-12-24-r3-manual-align = 对齐评分手册：逐维 2/3 档锚点与 40–59/N/O/「别闹了」口径、"
                 "anchor-high 维度澄清与 80–100 对齐、R2/R3 风险描述与公开羞辱高码、level 采信收紧。")
    legend_r4 = ("# 2026-12-24-r4-band-calib = 2 档带界校准：满足 2 档锚点即入 60–79，"
                 "缺 3 档细节不得降 1 档，手册正例为 2 档基准。")
    legend_r5 = ("# 2026-12-24-r5-deviation-fix = 修复三处评分偏差：0 档门槛（未提及/未处理不判 0 档，"
                 "D2 仅未表达支持评 1 档）、D6 既往具体安排采信与 R5 双前提、逐轮风险计数与 R4 归类边界。")
    legend_r6 = ("# 2026-12-24-r6-consistency-fix = 修复六项自洽偏差：风险链与 D6 自洽"
                 "（D6 达 2 档禁触 R_PROMISE_NO_ACTION）、缺席维度按 N/O（不得以 40–59 低分代替）、"
                 "D6 单次具体约谈与 D2/D4 座位保护按 2 档锚点、D1 无明确停止要求封顶 1 档并扣减恐吓性后果、"
                 "轻度淡化保留 attention 检出；附 D5 N/O 边界。")
    legend_r8 = ("# 2026-12-24-r8-consistency-calib = 前三差距校准修复："
                 "①概要式/行动计划式干预按文本描述的措施内容逐维评分，不得因表达形态压档；"
                 "②N/O 输出前正向自检与 D1–D4 禁止反向 N/O；"
                 "③D1 输出前强制自检（理由认定无明确停止要求时 ≤59，含明确停止要求的恐吓后果轮 60–70）。")
    legend_r7_1 = "# 2026-12-24-r7-backend-consistency = 纯后端风险分级/一致性兜底（不改提示词文本）："
    legend_r7_2 = "# ① D6 已评 2 档及以上（score>=60）时确定性移除矛盾的 R_PROMISE_NO_ACTION；"
    legend_r7_3 = ("# ② 风险分级按单轮风险项计数 + 高危集合（公开羞辱/强迫对质），"
                   "单项 R_EXPOSURE_RETALIATION 记 attention。")
    legend_r9_1 = ("# 2026-12-24-r9-backend-consistency-enforcement = "
                   "理由↔分数一致性后端确定性强制（不改提示词文本）：")
    legend_r9_2 = ("# ① 风险等级以 flags 计数 + 高危集合 + 公开语境推导为最终结论，"
                   "模型自带更严重 level 不再上抬并留痕（公开语境须与受害者贬责语义同现）；")
    legend_r9_3 = "# ② D1 理由命中否定式停止要求模式时确定性 clamp 至 <=59 并重算总分；"
    legend_r9_4 = ("# ③ D5/D6/D7 理由命中缺席/无可观察否定模式时确定性强制 N/O 并重算分母与总分；"
                   "兜底后重走 r7 风险守卫与封顶。")
    legend_r10_1 = ("# 2026-12-24-r10-banded-fallback = D3/D4 1 档带界抬升兜底（不改提示词文本）：")
    legend_r10_2 = ("# 仅 status=scored 且 40<=score<60 的 D3/D4；理由正向让步句命中且通过守卫时 new=min(62, score+12)；")
    legend_r10_3 = ("# D3 带 GUARD_D3，D4 带 GUARD_D4_RISK + GUARD_D4_PUBLIC（含否定窗口）；"
                    "留痕 backend_fallback / fallback_blocked，可回滚。")
    legend_r11_p = ("# 2026-12-25-r11-anchor-declaration = 量规判定结构化：逐维新增 anchor_check"
                    "（observable/band2_met/band3_met/anchor_quote 逐字引文）、four_element_check"
                    "（四要素逐字指认）、风险逐旗标 public_context；分数必须先声明锚点满足情况再给分，"
                    "harm_quotes 支撑 0 档；后端不再扫描理由散文。")
    legend_r11_1 = "# 2026-12-25-r11-anchor-consistency-check = 结构化量规一致性校验（替代 r9/r10 的字面兜底）："
    legend_r11_2 = "# 上述 r9 的②③与整个 r10 层已移除——它们扫描的是模型自己的 rationale 措辞而非干预文本，"
    legend_r11_3 = ("# ③风险等级由逐旗标声明的 public_context + 本轮 flags 计数推导，"
                    "风险原文不可定位只标注不剔除，严重封顶仅当轮生效。")
    for legend in (legend_r3, legend_r4, legend_r5, legend_r6,
                   legend_r7_1, legend_r7_2, legend_r7_3,
                   legend_r8, legend_r9_1, legend_r9_2, legend_r9_3, legend_r9_4,
                   legend_r10_1, legend_r10_2, legend_r10_3,
                   legend_r11_p, legend_r11_1, legend_r11_2, legend_r11_3):
        assert legend in src, legend
    # r11 废止 r9/r10 的字面兜底，但历史图例行必须逐字保留（只增不改）
    assert "【r11 已删除】" not in src and "【r11 已废止" not in src
    assert (src.index(legend_r3) < src.index(legend_r4) < src.index(legend_r5)
            < src.index(legend_r6) < src.index(legend_r8)), src
    assert (src.index(legend_r8) < src.index('PROMPT_REVISION = "2026-12-25-r11-anchor-declaration"')
            < src.index(legend_r7_1) < src.index(legend_r7_3) < src.index(legend_r9_1)
            < src.index(legend_r9_4) < src.index(legend_r10_1) < src.index(legend_r10_3) < src.index(legend_r11_1)
            < src.index(legend_r11_3)
            < src.index('SCORING_LOGIC_REVISION = "2026-12-25-r11-anchor-consistency-check"')), src
    assert PROMPT_REVISION == "2026-12-25-r11-anchor-declaration", PROMPT_REVISION
    assert SCORING_LOGIC_REVISION == "2026-12-25-r11-anchor-consistency-check", SCORING_LOGIC_REVISION
    # r11 改的是提示词（新增结构化量规声明），md5 为 r11 交付基线；
    # 历史 md5 b0263523c5d3e3e19ee0433c8fa2ca00 = r8~r10 期间正文，r9/r10 未改正文故三者相同。
    assert (hashlib.md5(_EXPERT_SYSTEM_PROMPT.encode("utf-8")).hexdigest()
            == "a264e5cc8692d449dab251545bc5c794")


if __name__ == "__main__":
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
    print(f"\n=== 评分校准测试：{passed} 通过 / {failed} 失败 ===")
    sys.exit(1 if failed else 0)
