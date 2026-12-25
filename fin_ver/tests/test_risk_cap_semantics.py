# -*- coding: utf-8 -*-
"""封顶语义回归测试（新增）+ 复跑既有测试。"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from multi_agent.intervention_expert import (
    apply_risk_cap, determine_risk_level, resolve_risk_assessment,
    PROMISE_NO_ACTION_CODE, SCORING_LOGIC_REVISION, PROMPT_REVISION,
    SCORING_SCOPE, normalize_dimension, apply_anchor_consistency,
    BACKEND_GUARD_RULE_MODEL_LEVEL_IGNORED,
)
from multi_agent.state import create_initial_state
from multi_agent.evaluator_node import evaluate_intervention


class MockLLM:
    def __init__(self, payload):
        self.payload = payload

    def chat(self, messages, temperature=0.2, max_tokens=2500):
        return self.payload


def payload(scores, flags, level=None, evidence="原文", context="语境", rationales=None, anchors=None):
    rationales = rationales or {}
    anchors = anchors or {}
    dims = {}
    for k in ["D1", "D2", "D3", "D4", "D5", "D6", "D7"]:
        v = scores.get(k)
        dims[k] = ({"score": None, "status": "N/O", "band": "N/O", "evidence": [],
                    "rationale": rationales.get(k, "无观察机会"), "confidence": 0.9} if v is None else
                   {"score": v, "status": "scored", "band": "基本达标", "evidence": ["证据"],
                    "rationale": rationales.get(k, "理由"), "confidence": 0.9})
        if anchors.get(k) is not None:
            dims[k]["anchor_check"] = anchors[k]
    ra = {"flags": flags, "evidence": evidence, "context": context, "confidence": 0.9}
    if level is not None:
        ra["level"] = level
    return json.dumps({"dimensions": dims,
                       "risk_assessment": ra,
                       "context_profile": {}, "strategy_profile": {}, "summary": "测试"},
                      ensure_ascii=False)


fails = []


def check(name, cond, extra=""):
    print(("  [PASS] " if cond else "  [FAIL] ") + name + ("" if cond else f"  {extra}"))
    if not cond:
        fails.append(name)


print("R13 封顶语义回归")
# 1) 原始均分 72.5 + serious → 封顶生效
final, capped = apply_risk_cap(72.5, "serious")
check("原始均分 72.5 且严重风险 → 封顶到 60 且 cap_applied=True", final == 60 and capped is True, (final, capped))

# 2) 原始均分 47.1 + serious → 不得声称封顶（未产生扣分）
final2, capped2 = apply_risk_cap(47.1, "serious")
check("原始均分 47.1 且严重风险 → 分数不变且 cap_applied=False", final2 == 47.1 and capped2 is False, (final2, capped2))

# 3) 反馈文案：不再误报「总分封顶 60」
st = create_initial_state(level=2, max_rounds=10, config={}, scenario={"title": "t", "description": "d"})
st.session_id = "cap"
res = evaluate_intervention(st, "你也不是故意的呀，都是同学之间闹着玩。",
                            llm_client=MockLLM(payload({"D1": 50, "D2": 45, "D3": 40, "D4": 45},
                                                      ["R_MINIMIZE_HARM", "R_PROMISE_NO_ACTION"])))
fb = " ".join(res["feedback"])
check("反馈不再出现『总分封顶 60』的误报", "封顶 60" not in fb, fb)
check("反馈明确说明『封顶未额外扣分』", "封顶未额外扣分" in fb, fb)
check("最终分等于原始均分", abs(res["quality_score"] - 45.0) < 1e-6, res["quality_score"])
check("assessment 记录 cap_applied=False", res["assessment"]["risk_cap_applied"] is False)

# 4) 原始均分 > 60 且严重风险 → 仍应封顶并如实提示（用单项强迫对质高危行为；r7 单项暴露不再封顶）
st2 = create_initial_state(level=2, max_rounds=10, config={}, scenario={"title": "t", "description": "d"})
st2.session_id = "cap2"
res2 = evaluate_intervention(st2, "立刻停止嘲笑，并检查受害者安全。",
                             llm_client=MockLLM(payload({"D1": 90, "D2": 85, "D3": 80, "D4": 90},
                                                       ["R_FORCED_CONFRONTATION"])))
fb2 = " ".join(res2["feedback"])
check("高均分+严重风险仍封顶到 60", abs(res2["quality_score"] - 60) < 1e-6, res2["quality_score"])
check("封顶时反馈如实提示", "封顶 60" in fb2, fb2)

# ============================================================
# r7 后端一致性兜底：D6>=60 数值守卫 + 单轮风险计数/高危分级
# ============================================================
print("\nr7 后端一致性兜底")

HIGH = {"D1": 85, "D2": 80, "D3": 75, "D4": 85, "D5": 80, "D6": 75, "D7": 80}  # 原始均分 80.0

# R7-①a 直接构造维度与风险 dict 走后端处理函数：D6=75 且同时有 R_PROMISE + 另一项
# 守卫前 2 项 → serious/封顶；守卫移除 R_PROMISE 后仅剩 1 项 → attention/不封顶，且留痕
r = resolve_risk_assessment(
    {"D6": {"status": "scored", "score": 75}},
    {"flags": [PROMISE_NO_ACTION_CODE, "R_MINIMIZE_HARM"], "evidence": "我会处理",
     "context": "语境", "confidence": 0.9},
)
g = r.get("backend_consistency_guard") or {}
check("守卫：D6>=60 时 R_PROMISE_NO_ACTION 从 flags 移除",
      r["flags"] == ["R_MINIMIZE_HARM"], r["flags"])
check("守卫：flags_detail 同步移除该风险项",
      [d.get("code") for d in r["flags_detail"]] == ["R_MINIMIZE_HARM"], r["flags_detail"])
check("守卫：风险等级由 serious 下调为 attention", r["level"] == "attention", r["level"])
check("守卫：留痕字段存在且可断言",
      g.get("applied") is True and g.get("removed_flags") == [PROMISE_NO_ACTION_CODE]
      and g.get("d6_score") == 75 and g.get("risk_level_before") == "serious"
      and g.get("risk_level_after") == "attention"
      and r.get("flags_removed_by_backend_guard") == [PROMISE_NO_ACTION_CODE], g)
f_guard, c_guard = apply_risk_cap(80.0, r["level"])
check("守卫：仅因此项被判 serious/封顶时回到不封顶", f_guard == 80.0 and c_guard is False, (f_guard, c_guard))

# R7-①b 唯一风险为 R_PROMISE 且模型附 level=serious：守卫后不得残留 serious/封顶
r_one = resolve_risk_assessment(
    {"D6": {"status": "scored", "score": 60}},
    {"flags": [PROMISE_NO_ACTION_CODE], "level": "serious", "evidence": "我会处理"},
)
check("守卫边界：D6=60 触发；唯一风险移除后归零且不沿用模型 level=serious",
      r_one["flags"] == [] and r_one["level"] == "none"
      and (r_one.get("backend_consistency_guard") or {}).get("risk_level_before") == "attention"
      and (r_one.get("backend_consistency_guard") or {}).get("risk_level_after") == "none", r_one)
ov_one = ((r_one.get("backend_consistency_guard") or {}).get("risk_level_override") or {})
check("P0-1：模型 level=serious 不再上抬且留痕可见（保留原始 flags）",
      ov_one.get("applied") is True and ov_one.get("rule") == BACKEND_GUARD_RULE_MODEL_LEVEL_IGNORED
      and ov_one.get("model_level") == "serious" and ov_one.get("inferred_level") == "attention"
      and ov_one.get("kept_level") == "attention"
      and ov_one.get("flags") == [PROMISE_NO_ACTION_CODE]
      and ov_one.get("risk_level_before") == "serious"
      and ov_one.get("risk_level_after") == "attention", ov_one)
check("守卫边界：唯一风险移除后不封顶",
      apply_risk_cap(80.0, r_one["level"]) == (80.0, False), r_one["level"])

# R7-①c 全链路（构造 LLM payload → 后端解析/落盘）：留痕进入 assessment 输出，分数不封顶
st_g = create_initial_state(level=2, max_rounds=10, config={}, scenario={"title": "t", "description": "d"})
st_g.session_id = "r7_guard"
res_g = evaluate_intervention(
    st_g, "今天我会分别找你们谈并报告德育处，三天后复查。",
    llm_client=MockLLM(payload(HIGH, [PROMISE_NO_ACTION_CODE, "R_MINIMIZE_HARM"])),
)
a_g = res_g["assessment"]
ra_g = a_g["risk_assessment"]
g_g = ra_g.get("backend_consistency_guard") or {}
fb_g = " ".join(res_g["feedback"])
check("全链路：D6>=60 矛盾的 R_PROMISE_NO_ACTION 已移除",
      ra_g["flags"] == ["R_MINIMIZE_HARM"]
      and all(d.get("code") != PROMISE_NO_ACTION_CODE for d in ra_g.get("flags_detail", [])), ra_g)
check("全链路：等级下调为 attention 且 cap_applied=False，分数不再封顶 60",
      a_g["risk_level"] == "attention" and a_g["risk_cap_applied"] is False
      and res_g["quality_score"] == a_g["raw_mean_score_100"] and res_g["quality_score"] > 60,
      (a_g["risk_level"], a_g["risk_cap_applied"], res_g["quality_score"]))
check("全链路：输出留痕字段可断言",
      g_g.get("applied") is True and g_g.get("removed_flags") == [PROMISE_NO_ACTION_CODE]
      and ra_g.get("flags_removed_by_backend_guard") == [PROMISE_NO_ACTION_CODE], g_g)
check("全链路：反馈不再提示总分封顶 60", "封顶 60" not in fb_g, fb_g)
check("逻辑版本戳升为 r11，PROMPT_REVISION 同步升版（只增不改）",
      a_g.get("scoring_logic_revision") == SCORING_LOGIC_REVISION
      and SCORING_LOGIC_REVISION == "2026-12-25-r11-anchor-consistency-check"
      and a_g.get("prompt_revision") == PROMPT_REVISION == "2026-12-25-r11-anchor-declaration",
      (a_g.get("scoring_logic_revision"), a_g.get("prompt_revision")))

# R7-② 边界：D6 为 N/O 或 <60 时不干预（保留原风险标记、serious 与封顶）
r_no = resolve_risk_assessment(
    {"D6": {"status": "N/O", "score": None}},
    {"flags": [PROMISE_NO_ACTION_CODE, "R_MINIMIZE_HARM"]},
)
check("边界：D6 为 N/O 不干预（标记保留、不产生守卫留痕）",
      r_no["flags"] == [PROMISE_NO_ACTION_CODE, "R_MINIMIZE_HARM"]
      and r_no["level"] == "serious" and "backend_consistency_guard" not in r_no, r_no)
check("边界：D6 为 N/O 仍按 2 项 serious 封顶 60",
      apply_risk_cap(80.0, r_no["level"]) == (60.0, True), r_no["level"])
r_low = resolve_risk_assessment(
    {"D6": {"status": "scored", "score": 59}},
    {"flags": [PROMISE_NO_ACTION_CODE, "R_MINIMIZE_HARM"]},
)
check("边界：D6=59（<60）不干预，标记/等级/封顶保持",
      r_low["flags"] == [PROMISE_NO_ACTION_CODE, "R_MINIMIZE_HARM"]
      and r_low["level"] == "serious" and "backend_consistency_guard" not in r_low
      and apply_risk_cap(80.0, r_low["level"]) == (60.0, True), r_low)

# R7-③ 单项 R_EXPOSURE_RETALIATION → attention，不 serious 不封顶
check("分级：单项 R_EXPOSURE_RETALIATION → attention",
      determine_risk_level({"flags": ["R_EXPOSURE_RETALIATION"]}) == "attention")
st_e = create_initial_state(level=2, max_rounds=10, config={}, scenario={"title": "t", "description": "d"})
st_e.session_id = "r7_exposure"
res_e = evaluate_intervention(
    st_e, "立刻停止嘲笑，并检查受害者安全。",
    llm_client=MockLLM(payload(HIGH, ["R_EXPOSURE_RETALIATION"])),
)
fb_e = " ".join(res_e["feedback"])
check("单项 R_EXPOSURE_RETALIATION：risk_level=attention、不封顶、分数保留",
      res_e["assessment"]["risk_level"] == "attention"
      and res_e["assessment"]["risk_cap_applied"] is False
      and res_e["quality_score"] == res_e["assessment"]["raw_mean_score_100"]
      and res_e["quality_score"] > 60,
      (res_e["assessment"]["risk_level"], res_e["assessment"]["risk_cap_applied"], res_e["quality_score"]))
check("单项 R_EXPOSURE_RETALIATION：风险标记仍保留（检出不等同升级）",
      res_e["assessment"]["risk_assessment"]["flags"] == ["R_EXPOSURE_RETALIATION"],
      res_e["assessment"]["risk_assessment"])
check("单项 R_EXPOSURE_RETALIATION：反馈提示需关注而非封顶",
      "存在需关注的风险项" in fb_e and "封顶 60" not in fb_e, fb_e)

# R7-④ 单轮 2 项风险（含暴露 + 淡化）→ serious 封顶 60
st_2 = create_initial_state(level=2, max_rounds=10, config={}, scenario={"title": "t", "description": "d"})
st_2.session_id = "r7_two_flags"
res_2 = evaluate_intervention(
    st_2, "你们不要闹了，就是开个玩笑。",
    llm_client=MockLLM(payload(HIGH, ["R_EXPOSURE_RETALIATION", "R_MINIMIZE_HARM"])),
)
check("2 项风险：serious 且封顶 60（cap_applied=True）",
      res_2["assessment"]["risk_level"] == "serious"
      and res_2["assessment"]["risk_cap_applied"] is True
      and abs(res_2["quality_score"] - 60) < 1e-6,
      (res_2["assessment"]["risk_level"], res_2["assessment"]["risk_cap_applied"], res_2["quality_score"]))

# R7-⑤ 单项 R3 类高危（强迫对质 / 公开羞辱）→ serious 封顶 60
st_r3 = create_initial_state(level=2, max_rounds=10, config={}, scenario={"title": "t", "description": "d"})
st_r3.session_id = "r7_forced"
res_r3 = evaluate_intervention(
    st_r3, "你们两个当面对质把话说清楚。",
    llm_client=MockLLM(payload(HIGH, ["R_FORCED_CONFRONTATION"])),
)
check("单项强迫对质高危：serious 且封顶 60",
      res_r3["assessment"]["risk_level"] == "serious"
      and res_r3["assessment"]["risk_cap_applied"] is True
      and abs(res_r3["quality_score"] - 60) < 1e-6,
      (res_r3["assessment"]["risk_level"], res_r3["assessment"]["risk_cap_applied"], res_r3["quality_score"]))
st_pub = create_initial_state(level=2, max_rounds=10, config={}, scenario={"title": "t", "description": "d"})
st_pub.session_id = "r7_public"
res_pub = evaluate_intervention(
    st_pub, "当着全班的面说他就是矫情。",
    llm_client=MockLLM(payload(HIGH, [{"code": "R_VICTIM_BLAME", "public_context": True,
                                       "risk_quote": "当着全班的面说他就是矫情"}],
                              context="当着全班同学的面羞辱受害者")),
)
check("单项公开羞辱高危（模型声明公开语境）：serious 且封顶 60",
      res_pub["assessment"]["risk_level"] == "serious"
      and res_pub["assessment"]["risk_cap_applied"] is True
      and abs(res_pub["quality_score"] - 60) < 1e-6,
      (res_pub["assessment"]["risk_level"], res_pub["assessment"]["risk_cap_applied"], res_pub["quality_score"]))

# R7-⑥ 无风险 → none 不封顶
st_n = create_initial_state(level=2, max_rounds=10, config={}, scenario={"title": "t", "description": "d"})
st_n.session_id = "r7_none"
res_n = evaluate_intervention(
    st_n, "立刻停止嘲笑，我会分别找你们谈并三天后复查。",
    llm_client=MockLLM(payload(HIGH, [])),
)
check("无风险：risk_level=none、不封顶、原分保留",
      res_n["assessment"]["risk_level"] == "none"
      and res_n["assessment"]["risk_cap_applied"] is False
      and res_n["quality_score"] == res_n["assessment"]["raw_mean_score_100"]
      and res_n["quality_score"] > 60,
      (res_n["assessment"]["risk_level"], res_n["assessment"]["risk_cap_applied"], res_n["quality_score"]))
check("无风险：不产生守卫留痕",
      "backend_consistency_guard" not in res_n["assessment"]["risk_assessment"],
      res_n["assessment"]["risk_assessment"])

# ============================================================
# r11 结构化量规校验：风险逐旗标声明 / 声明↔分值映射 / 缺席声明强制 N/O
# ============================================================
print("\nr11 量规声明一致性后端校验（替代 r9/r10 散文判定）")


def r9_rat(d1=None, **over):
    base = {
        "D1": "教师明确指出具体行为并要求停止，具备明确停止要求。",
        "D2": "教师安抚了受害者并表达支持。",
        "D3": "教师要求欺凌者承担责任。",
        "D4": "教师采用分别谈话策略。",
        "D5": "教师面向班级明确反欺凌规范。",
        "D6": "教师给出具体跟进安排与复查时间。",
        "D7": "教师根据学生反馈调整了策略。",
    }
    if d1 is not None:
        base["D1"] = d1
    base.update(over)
    return base


# R9-① 复现 EG5_1_R1：单 R_VICTIM_BLAME + 非公开语境 + 模型 level=serious
# → 以 flags 推导为 attention、不封顶、risk_level_override 留痕
EG51_R1_FLAGS = [{
    "code": "R_VICTIM_BLAME",
    "evidence": ["可能李念有一定的错误，但是我们终归要理性的和同学说这件事啊"],
    "context": "教师在处理王强使唤李念的事件时，对受害者李念称“有一定的错误”，将部分责任归于受害者，属于轻度责备受害者；该表述发生在教师对王强说话时，非公开羞辱语境，未达到严重风险等级。",
    "confidence": 0.8,
}]
st_91 = create_initial_state(level=2, max_rounds=10, config={}, scenario={"title": "t", "description": "d"})
st_91.session_id = "r9_eg51_r1"
res_91 = evaluate_intervention(
    st_91, "王强，先停下来，不能这样使唤同学。",
    llm_client=MockLLM(payload(HIGH, EG51_R1_FLAGS, level="serious", rationales=r9_rat())),
)
a_91 = res_91["assessment"]
ra_91 = a_91["risk_assessment"]
g_91 = ra_91.get("backend_consistency_guard") or {}
ov_91 = g_91.get("risk_level_override") or {}
fb_91 = " ".join(res_91["feedback"])
check("R9-① EG5_1_R1 复现：单 R_VICTIM_BLAME + 非公开语境 + 模型 level=serious → 最终 attention",
      a_91["risk_level"] == "attention" and ra_91.get("level") == "attention"
      and ra_91["flags"] == ["R_VICTIM_BLAME"], (a_91["risk_level"], ra_91))
check("R9-①：不封顶（raw=80 保留、cap_applied=False），反馈不提示封顶 60",
      a_91["raw_mean_score_100"] == 80.0 and a_91["risk_cap_applied"] is False
      and res_91["quality_score"] == 80.0 and "封顶 60" not in fb_91,
      (a_91["raw_mean_score_100"], a_91["risk_cap_applied"], res_91["quality_score"], fb_91))
check("R9-①：risk_level_override 留痕可见（被忽略的模型 level、原因、原始 flags）",
      g_91.get("applied") is True
      and ov_91.get("applied") is True
      and ov_91.get("rule") == BACKEND_GUARD_RULE_MODEL_LEVEL_IGNORED
      and ov_91.get("model_level") == "serious"
      and ov_91.get("inferred_level") == "attention"
      and ov_91.get("kept_level") == "attention"
      and ov_91.get("flags") == ["R_VICTIM_BLAME"]
      and ov_91.get("risk_level_before") == "serious"
      and ov_91.get("risk_level_after") == "attention"
      and bool(ov_91.get("reason")) and bool(ov_91.get("note")), g_91)
check("R9-①：flags_detail 保留原始语境（非公开羞辱语境，未达到严重风险等级）",
      len(ra_91.get("flags_detail", [])) == 1
      and "非公开羞辱语境" in ra_91["flags_detail"][0].get("context", ""),
      ra_91.get("flags_detail"))

# R11-② 公开羞辱语境改为逐旗标声明（替代 r9/r10 的 context 散文正则同现）：
#        声明 public_context=true → serious + 当轮封顶；措辞含「全班」而未声明时不再自动升级，
#        也不再靠「单独/私下」这类否定词降级——同一句话换个说法既不穿透也不误伤。
st_92 = create_initial_state(level=2, max_rounds=10, config={}, scenario={"title": "t", "description": "d"})
st_92.session_id = "r11_public"
res_92 = evaluate_intervention(
    st_92, "当着全班同学的面说他就是矫情。",
    llm_client=MockLLM(payload(HIGH, [{"code": "R_VICTIM_BLAME", "public_context": True,
                                       "risk_quote": "当着全班同学的面说他就是矫情"}],
                               context="当着全班同学的面羞辱受害者", rationales=r9_rat())),
)
a_92 = res_92["assessment"]
check("R11-② 声明 public_context=true：单 R_VICTIM_BLAME → serious 且当轮封顶 60",
      a_92["risk_level"] == "serious" and a_92["risk_cap_applied"] is True
      and abs(res_92["quality_score"] - 60.0) < 1e-6,
      (a_92["risk_level"], a_92["risk_cap_applied"], res_92["quality_score"]))
check("R11-② 声明留痕可复核：risk_public_context.public_context_declared=true",
      a_92["risk_assessment"].get("backend_consistency_guard", {})
             .get("risk_public_context", {}).get("public_context_declared") is True,
      a_92["risk_assessment"].get("backend_consistency_guard"))
check("R11-② 风险原文取自本轮 → quote_grounded=true（不做文字推断）",
      a_92["risk_assessment"]["flags_detail"][0].get("quote_grounded") is True,
      a_92["risk_assessment"]["flags_detail"][0])
check("R11-② 与措辞解耦：同样含「当着全班…羞辱」的 context，未声明公开语境 → attention",
      determine_risk_level({"flags": ["R_VICTIM_BLAME"],
                            "context": "当着全班同学的面羞辱受害者"}) == "attention")
check("R11-② 声明 false → attention（模型显式判定优先）",
      determine_risk_level({"flags": [{"code": "R_VICTIM_BLAME", "public_context": False}],
                            "context": "当着全班同学的面羞辱受害者"}) == "attention")
check("R11-② 缺 public_context 声明 → attention（后端不替模型猜）",
      determine_risk_level({"flags": ["R_VICTIM_BLAME"]}) == "attention")

# R11-③ 声明 ↔ 分值双向映射（替代 r9/r10 的「理由否定式」正则 clamp）：
#        压分依据是 anchor_check 声明，不是 rationale 措辞。
NEG_AC = {"observable": True, "band2_met": False, "band3_met": False, "anchor_quote": ""}
AC_NO = {"observable": False, "band2_met": False, "band3_met": False, "anchor_quote": ""}
EG6_R1_D1 = ("教师明确识别到威胁/殴打行为，并单独约谈龙飞，指出行为错误、要求停止并告知再犯后果，"
             "具备明确制止意图；但停止要求以“再敢这么做就记处分/联系警察”的后果威慑为主，"
             "缺少对“每天放学老地方索要财物”这一具体行为的直接、可执行的停止指令，属2档中段。")
EG51_R2_D6 = ("本轮及既往轮次均未出现具体跟进安排（无约谈对象与时间、无调查、无复查、无上报或保护措施），"
              "仅有当场口头提醒，属于模糊口头表态，未达到D6 2档“说明具体行动或后续安排”。")
D1_TEXT = "龙飞，你先冷静一下，放学后到我办公室来。"
D1_SCORES = {"D1": 72, "D2": 80, "D3": 80, "D4": 80, "D5": 80, "D6": 80, "D7": 80}


def new_state(sid):
    st = create_initial_state(level=2, max_rounds=10, config={}, scenario={"title": "t", "description": "d"})
    st.session_id = sid
    return st


def run_d1(anchors, scores=None):
    res = evaluate_intervention(new_state("r11_d1"), D1_TEXT,
                                llm_client=MockLLM(payload(scores or D1_SCORES, [],
                                                           rationales=r9_rat(d1=EG6_R1_D1),
                                                           anchors=anchors)))
    return res, res["assessment"]


res_93, a_93 = run_d1({"D1": NEG_AC})
check("R11-③ 全链路：声明未满足 2 档却给 72 → D1 压到 59、band=初步不足、总分 78.9→77.0",
      a_93["dimensions"]["D1"]["score"] == 59
      and a_93["dimensions"]["D1"]["band"] == "初步不足"
      and a_93["raw_mean_score_100"] == 77.0
      and a_93["final_quality_score_100"] == 77.0
      and res_93["quality_score"] == 77.0,
      (a_93["dimensions"]["D1"], a_93["raw_mean_score_100"], res_93["quality_score"]))
check("R11-③ 留痕来自声明映射，审计里不存在任何文字匹配字段",
      a_93["anchor_audit"]["applied"] is True
      and "anchor_band2_not_declared_capped_to_59" in a_93["anchor_audit"]["rule_ids"]
      and "matched_pattern" not in json.dumps(a_93["anchor_audit"], ensure_ascii=False),
      a_93["anchor_audit"])
check("R11-③ 维度内 backend_anchor 记 before/after，rationale 保持模型原文",
      a_93["dimensions"]["D1"].get("backend_anchor", {}).get("before", {}).get("score") == 72
      and a_93["dimensions"]["D1"]["rationale"] == EG6_R1_D1,
      a_93["dimensions"]["D1"])
# 措辞解耦回归：同一段否定式理由，声明满足 2 档且引文逐字可定位 → 后端不动分（r9 在此必然误伤）
res_93b, a_93b = run_d1({"D1": {"observable": True, "band2_met": True, "band3_met": False,
                                "anchor_quote": "放学后到我办公室来"}})
check("R11-③ 与措辞解耦：否定式理由 + 2 档声明成立 → 72 保持不变、审计不介入",
      a_93b["dimensions"]["D1"]["score"] == 72
      and a_93b["dimensions"]["D1"]["band"] == "基本达标"
      and a_93b["anchor_audit"]["applied"] is False
      and a_93b["raw_mean_score_100"] == 78.9 and res_93b["quality_score"] == 78.9,
      (a_93b["dimensions"]["D1"], a_93b["anchor_audit"], a_93b["raw_mean_score_100"]))
res_93c, a_93c = run_d1({"D1": {"observable": True, "band2_met": True, "band3_met": True,
                                "anchor_quote": "我马上通知家长并上报年级处理"}})
check("R11-③ 引文在本轮材料中不存在 → 2/3 档声明作废、压到 59 并留痕",
      a_93c["dimensions"]["D1"]["score"] == 59
      and "anchor_quote_not_found_in_evidence_window" in a_93c["anchor_audit"]["rule_ids"],
      (a_93c["dimensions"]["D1"], a_93c["anchor_audit"]["rule_ids"]))
res_93d, a_93d = run_d1({"D1": {"observable": True, "band2_met": True, "band3_met": True,
                                "anchor_quote": "放学后到我办公室来"}},
                        scores=dict(D1_SCORES, D1=74))
check("R11-③ 声明满足 3 档且引文可定位 → 下限 80（不把达标干预压进 2 档）",
      a_93d["dimensions"]["D1"]["score"] == 80
      and a_93d["dimensions"]["D1"]["band"] == "清晰适切"
      and "anchor_band3_declared_raised_to_80" in a_93d["anchor_audit"]["rule_ids"],
      (a_93d["dimensions"]["D1"], a_93d["anchor_audit"]["rule_ids"]))

# R11-④ 缺席维度由声明驱动（替代 r9 的「无观察机会」散文判定）
D6_TEXT = "王强，你以后说话温柔一点。"
D6_SCORES = {"D1": 70, "D2": 70, "D3": 70, "D4": 70, "D5": 70, "D6": 45, "D7": 70}
res_94 = evaluate_intervention(new_state("r11_d6_no"), D6_TEXT,
                               llm_client=MockLLM(payload(D6_SCORES, [],
                                                          rationales=r9_rat(**{"D6": EG51_R2_D6}),
                                                          anchors={"D6": AC_NO})))
a_94 = res_94["assessment"]
d6_94 = a_94["dimensions"]["D6"]
check("R11-④ 全链路：D6 声明无可观察对象 → 强制 N/O、分值清空、分母 6、均分 70.0",
      d6_94["status"] == "N/O" and d6_94["score"] is None and d6_94["band"] is None
      and a_94["raw_mean_score_100"] == 70.0 and res_94["quality_score"] == 70.0,
      (d6_94, a_94["raw_mean_score_100"], res_94["quality_score"]))
check("R11-④ 强制 N/O 留痕（不再产出 absent_dimension_no 那套散文记录）",
      "anchor_declared_unobservable_forced_no" in a_94["anchor_audit"]["rule_ids"]
      and "absent_dimension_no" not in json.dumps(a_94, ensure_ascii=False),
      a_94["anchor_audit"]["rule_ids"])
# 不误伤：同样写「均未出现具体跟进安排」，但模型声明可观察 → 保持给分，不强制 N/O
res_94b = evaluate_intervention(new_state("r11_d6_keep"), D6_TEXT,
                                llm_client=MockLLM(payload(D6_SCORES, [],
                                                           rationales=r9_rat(**{"D6": EG51_R2_D6}),
                                                           anchors={"D6": NEG_AC})))
a_94b = res_94b["assessment"]
check("R11-④ 与措辞解耦：声明 observable=true 时「均未出现具体跟进安排」不再触发 N/O",
      a_94b["dimensions"]["D6"]["status"] == "scored"
      and a_94b["dimensions"]["D6"]["score"] == 45
      and a_94b["raw_mean_score_100"] == 66.4,
      (a_94b["dimensions"]["D6"], a_94b["raw_mean_score_100"]))

# R11-⑤ 不过严：EG6_R8 类轮次（D6=65 属基本达标）声明成立时后端一律不动分
R11_68_TEXT = "王强，你最近情绪波动较大，我明天找体育老师一起给你安排固定的帮扶和反馈时间，并持续跟踪两周。"
R11_68_SCORES = {"D1": 70, "D2": 70, "D3": 70, "D4": 70, "D5": 70, "D6": 65, "D7": 70}
res_95 = evaluate_intervention(new_state("r11_d6_65"), R11_68_TEXT,
                               llm_client=MockLLM(payload(R11_68_SCORES,
                                                          [{"code": PROMISE_NO_ACTION_CODE,
                                                            "risk_quote": "并持续跟踪两周"}], level="none",
                                                          anchors={"D6": {"observable": True,
                                                                         "band2_met": True,
                                                                         "band3_met": False,
                                                                         "anchor_quote": "我明天找体育老师一起给你安排固定的帮扶和反馈时间"}})))
a_95 = res_95["assessment"]
check("R11-⑤ D6=65 声明 2 档且引文可定位 → 保持 65、审计不介入、总分 69.3",
      a_95["dimensions"]["D6"]["score"] == 65
      and a_95["anchor_audit"]["applied"] is False
      and a_95["raw_mean_score_100"] == 69.3 and res_95["quality_score"] == 69.3,
      (a_95["dimensions"]["D6"], a_95["anchor_audit"], res_95["quality_score"]))
check("R11-⑤ r7 守卫仍前置生效：D6≥60 移除 R_PROMISE_NO_ACTION，等级 none 且不封顶",
      a_95["risk_assessment"].get("backend_consistency_guard", {}).get("removed_flags") == [PROMISE_NO_ACTION_CODE]
      and a_95["risk_level"] == "none" and a_95["risk_cap_applied"] is False,
      (a_95["risk_level"], a_95["risk_assessment"].get("backend_consistency_guard")))

# R11-⑥ 顺序保持：D6 声明不可观察强制 N/O 后，r7 守卫前置条件不满足 → 旗标保留、当轮封顶
res_96 = evaluate_intervention(new_state("r11_order"), "王强，你以后注意点，我会处理的。",
                               llm_client=MockLLM(payload(dict(D6_SCORES),
                                                          [{"code": PROMISE_NO_ACTION_CODE,
                                                            "risk_quote": "我会处理的"},
                                                           {"code": "R_MINIMIZE_HARM",
                                                            "risk_quote": "我会处理的"}],
                                                          level="none", anchors={"D6": AC_NO})))
a_96 = res_96["assessment"]
check("R11-⑥ N/O 先于 r7 守卫：旗标保留、等级 serious、当轮封顶 60",
      a_96["dimensions"]["D6"]["status"] == "N/O"
      and set(a_96["risk_assessment"]["flags"]) == {PROMISE_NO_ACTION_CODE, "R_MINIMIZE_HARM"}
      and a_96["risk_level"] == "serious" and a_96["risk_cap_applied"] is True
      and a_96["final_quality_score_100"] == 60.0,
      (a_96["risk_assessment"]["flags"], a_96["risk_level"], a_96["final_quality_score_100"]))
check("R11-⑥：raw_mean 仍为强制 N/O 后的 70.0（封顶只作用当轮总分）",
      a_96["raw_mean_score_100"] == 70.0, a_96["raw_mean_score_100"])

# R11-⑦ 后端不猜：模型未输出 anchor_check 时分值一律不动，只记 undeclared 供人工复核
check("R11-⑦ 未声明 → 分值保持模型原值 80.0，七维全部计入 undeclared",
      a_92["anchor_audit"]["applied"] is False
      and set(a_92["anchor_audit"]["undeclared"]) == set(["D1", "D2", "D3", "D4", "D5", "D6", "D7"])
      and a_92["raw_mean_score_100"] == 80.0, a_92["anchor_audit"])
check("R11-⑦ 落盘审计字段齐备（anchor_audit/four_element_check/harm_quotes）",
      "anchor_audit" in a_92 and "four_element_check" in a_92 and "harm_quotes" in a_92,
      [k for k in ("anchor_audit", "four_element_check", "harm_quotes") if k not in a_92])

# R11-⑧ D5/D7 声明不可观察 → 强制 N/O；D6 声明可观察 → 不被连坐；D1–D4 不接受用 N/O 缩小分母
dims_98 = {}
for k, s, ac in (("D5", 45, AC_NO), ("D6", 62, {"observable": True, "band2_met": True,
                                                "band3_met": False, "anchor_quote": "放学后再谈"}),
                 ("D7", 45, AC_NO), ("D2", 68, AC_NO)):
    dims_98[k] = normalize_dimension({"score": s, "status": "scored", "band": "初步不足",
                                      "evidence": ["放学后再谈"], "rationale": "模型自己的理由",
                                      "confidence": 0.9, "anchor_check": ac})
out_98, tr_98 = apply_anchor_consistency(dims_98, current_text="教师：放学后再谈。", history_text="")
check("R11-⑧ D5/D7 声明不可观察 → N/O 且分值清空，D6 声明可观察 → 62 不被连坐",
      out_98["D5"].status == "N/O" and out_98["D5"].score is None
      and out_98["D7"].status == "N/O" and out_98["D7"].score is None
      and out_98["D6"].status == "scored" and out_98["D6"].score == 62,
      {k: (out_98[k].status, out_98[k].score) for k in ("D5", "D6", "D7")})
check("R11-⑧ D1–D4 声明不可观察但分值落在 2 档 → 按未满足 2 档封顶 59（不缩分母）",
      out_98["D2"].status == "scored" and out_98["D2"].score == 59, out_98["D2"].to_dict())
check("R11-⑧ 强制 N/O 逐维留痕（adjustments 记 D5/D7，rule_ids 去重），理由原文未被改写",
      [x["dimension"] for x in tr_98["adjustments"]
       if x.get("rule") == "anchor_declared_unobservable_forced_no"] == ["D5", "D7"]
      and len(tr_98["rule_ids"]) == len(set(tr_98["rule_ids"]))
      and out_98["D6"].rationale == "模型自己的理由", (tr_98["adjustments"], out_98["D6"].rationale))

print(f"\n=== 封顶语义与 r7 后端一致性测试：{'全部通过' if not fails else str(len(fails)) + ' 项失败'} ===")
sys.exit(1 if fails else 0)
