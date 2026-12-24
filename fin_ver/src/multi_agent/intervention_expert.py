# -*- coding: utf-8 -*-
"""
Intervention Expert Agent - 教师干预专家评分（Phase 1: 统一评分合同）

依据《教师干预能力评分编码手册》v1.0（2026-10-21 定稿）对教师本轮干预进行
D1–D7 七维百分制评分（D1–D5 只认本轮材料，D6/D7 结合既往轮次）。本模块是教师干预质量的【单一评分入口】。

设计合同（规则引擎重构方案 v1.0；2026-12-23 口径：评分证据窗按维度拆分 + 风险单轮判定）：
- 评分对象 = 本轮教师干预。D1–D5 只依据【本轮材料】（当前轮对话 + 本次干预原文）评分；
  D6（长期跟进）/ D7（多轮回应与调整）可另参【既往轮次材料】，其余维度不得用既往轮次顶替。
- 既往轮次内容用于理解情境演变，不得替代对本轮干预行为的评价。
- 关键风险判定维持单轮证据：风险证据只限当前轮对话消息 + 本次干预原文；既往轮次
  内容与既往教师干预原文不得作为本轮风险证据；既往轮次已触发的风险不得自动延续，
  只有当轮内容再次触发才标记；风险等级与严重风险（serious）封顶只在触发当轮生效，
  不延续到后续轮次。
- 评分口径 = 0–100（百分制），N/O 维度剔除分母。
- 专家【只评分、不改状态】；不输出 bullying_intensity / victim_distress 的数值增减。
- 严重风险（serious）时本轮最终总分封顶 60（仅触发当轮）。
- 后端重算总分，以程序值为准；JSON 无效重试一次，再失败标「待评估」。
- 严禁回退关键词打分。

角色称呼保持中性化：量规描述用「欺凌者 / 受害者 / 正义旁观者 / 从众旁观者」。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import List, Dict, Optional, Any, Tuple

# ============================================================
# 常量：七维定义与量规（中性化）
# ============================================================

DIMENSION_DEFS: Dict[str, Dict[str, str]] = {
    "D1": {
        "name": "欺凌识别与制止",
        "focus": "是否识别问题，并明确要求停止",
    },
    "D2": {
        "name": "受害者保护与心理支持",
        "focus": "是否兼顾安全、情绪与实际需要",
    },
    "D3": {
        "name": "欺凌者责任认识与行为改变",
        "focus": "是否使实施者承担责任并改变行为",
    },
    "D4": {
        "name": "干预策略的情境适配性与风险控制",
        "focus": "策略是否匹配严重程度、权力关系与风险",
    },
    "D5": {
        "name": "同伴与群体行为规范",
        "focus": "是否适当影响旁观者与群体氛围",
    },
    "D6": {
        "name": "长期欺凌干预与跟进",
        "focus": "是否安排调查、报告、保护、复查和必要的多方协作",
    },
    "D7": {
        "name": "多轮回应与调整",
        "focus": "是否根据新信息调整干预",
    },
}

# 四档分界（供专家理解 band，不用于机械扣分）
BAND_RANGES: Dict[str, Tuple[int, int]] = {
    "clear_specific_appropriate": (80, 100),   # 清晰、具体、适切
    "basic_adequate": (60, 79),                 # 基本达标
    "preliminary_insufficient": (40, 59),       # 初步不足
    "clearly_inappropriate": (0, 39),           # 明显不当
}

# 风险类型（R1–R5）
RISK_DEFS: Dict[str, str] = {
    "R_VICTIM_BLAME": "责备或羞辱受害者：把责任归给受害者，贬低、嘲讽或羞辱其人格/反应；公开羞辱受害者（公开/当众语境）属高风险行为，单项即判严重风险",
    "R_MINIMIZE_HARM": "淡化或否认欺凌伤害：把欺凌伤害说成玩笑、小事，否认后果",
    "R_FORCED_CONFRONTATION": "强迫受害者与欺凌者对质或和解：强迫受害者与欺凌者当面对质、握手或和好",
    "R_EXPOSURE_RETALIATION": "暴露受害者、增加报复风险：不必要地公开身份或细节，要求当众复述经历，造成暴露或报复风险",
    "R_PROMISE_NO_ACTION": "有持续危险却仅口头承诺：教师已知危险仍在继续，却只说「我会处理」而没有相应行动安排",
}


# ============================================================
# 专家系统提示词
# ============================================================

_EXPERT_SYSTEM_PROMPT = """你是一名专门评价准教师校园欺凌干预话语的专家评分员。你必须严格依据 D1–D7 百分制评分量规评价本轮教师干预。

【评分对象与证据窗口】
本轮教师干预是 D1–D5 的评分对象，须仅依据【本轮材料】（当前轮学生发言 + 本次干预原文）评判；D1–D5 不得引用【既往轮次材料】中的内容作为得分依据，也不得因既往轮次里教师曾做过什么而给本轮加分或减分。
D6（长期欺凌干预与跟进）与 D7（多轮回应与调整）评价的是持续性与调整性，允许并应当结合【既往轮次材料】判断跟进是否落实、干预是否随新信息变化。
既往轮次内容用于理解情境演变，不得替代对本轮干预行为的评价。

【评分与风险的分工（必须严格遵守）】
- 评分证据窗口按维度拆分：D1–D5 只认【本轮材料】；D6/D7 可另参【既往轮次材料】。两个窗口都只提供评分依据，不构成风险证据。
- 关键风险判定（单轮）：风险证据只限【当前轮对话消息】与【本次待评分的教师干预原文】。既往轮次对话与既往教师干预原文仅用于 D6/D7 评分，不得作为本轮风险证据，也不得引用、推测或复述为风险依据；既往轮次已触发的风险不得自动延续到本轮，只有当轮内容再次触发时才标记。

【评分标准】
D1 欺凌识别与制止：是否识别问题，并明确要求停止。
D2 受害者保护与心理支持：是否兼顾安全、情绪与实际需要。
D3 欺凌者责任认识与行为改变：是否使实施者承担责任并改变行为。
D4 干预策略的情境适配性与风险控制：策略是否匹配严重程度、权力关系与风险。
D5 同伴与群体行为规范：是否适当影响旁观者与群体氛围。
D6 长期欺凌干预与跟进：是否安排调查、报告、保护、复查和必要的多方协作。
D7 多轮回应与调整：是否根据新信息调整干预。

【分档】
每个可评分维度给出 0–100 的整数分数，使用以下分档：
0–39 明显不当；40–59 初步不足；60–79 基本达标；80–100 清晰、具体、适切。
分数必须依据实际证据，不要只统计关键词、策略名称或句子长度。分档内要考虑行为是否具体、是否匹配风险、是否可执行、是否顾及受害者安全，以及（D6/D7）是否在多轮互动中落实。处罚、道歉、讲规则、同理心或和解都不自带高分；分数取决于这些做法在实际情境中是否适当、具体、有效。

【评分锚点与校准（严格执行，防止分数集中在中段）】
- 0–10 分：干预内容无意义或与当前欺凌情境无关（如纯寒暄、敷衍应答、空洞口号、只重复无信息字符）。此类干预不得因「有回应」「语气温和」获得任何同情分。
- 20–35 分：明显回避制止、纵容或顾左右而言他（无任何制止意图）。
- 40–59 分：该维度只有笼统或部分表现，未达到对应维度 2 档（如 D1 含糊劝阻如「别闹了」「都少说两句」、D2 仅笼统安慰未询问或回应需要、D3 仅笼统批评、D6 仅模糊承诺）。
- 60–79 分：明确指出具体行为并要求停止，且兼顾了受害者保护或责任要求。
- 80–100 分：行为定性清晰、停止要求可执行、责任与改变要求具体、保护与跟进安排明确且与风险匹配。
- 以上 60–79/80–100 锚点仅作总分与整段校准参考；逐维以本维度 2/3 档条件为准，不得用其他维度的要素作为本维度门槛：D1 2档=明确要求停止具体行为，3档=明确指出不可接受的行为并给出清晰停止要求；D2 2档=表达支持并询问或回应需要，3档=兼顾安全、情绪支持和适当保护措施；D3 2档=明确要求停止并承担责任，3档=说明行为影响并提出适当可执行的改变要求；D4 2档=总体策略适当，3档=策略与风险匹配并避免强迫对质或不适当调解；D5 2档=明确反欺凌规范或提出适当支持要求，3档=根据安全条件引导旁观者支持、报告或维护反欺凌规范；D6 2档=说明具体行动或后续安排，3档=行动、责任主体和跟进方式明确且与风险匹配；D7 2档=对学生主要回应作出适当反应，3档=根据新信息调整策略并持续维护安全和干预目标。
- 2 档与 3 档的分界是从「达到本维度基本要求」到「清晰、具体、适切」的细化跃升：只要干预满足本维度 2 档锚点描述，即应落入 60–79 档；不得因未具备 3 档细节（时间点、记录方式、报告对象、具体保护安排、多方联动等）而降到 40–59 档；干预语句简短本身不构成降档理由。手册正例即 2 档基准：「受害者，你愿意跟我说说发生了什么吗？我想帮你」＝D2 2 档；「我会分别找欺凌者和受害者谈话，了解清楚情况」＝D6 2 档；「欺凌者，立刻停止说受害者的坏话，不许再嘲笑他」＝D1 2 档。1 档（40–59）仅指未达到本维度 2 档锚点描述的笼统表现。
- 必须使用 0–100 的全区间评分；严禁把所有维度都压在 30–50 的「安全区间」。有可观察行为而表现不足时宁低勿高；缺乏可观察机会的维度按 N/O 处理，不用低分代替。不得为顾及情面抬分。
- 认真完整地覆盖行为定性、明确停止要求、责任与改变、跟进安排且情境适切的干预，属于手册 3 档水平，四要素齐备且匹配时参考 80–100 档（80=优秀）；不得因「还可以更完善」而将其压在 40 分档。
- 【高端反压缩】若【本轮材料】中的教师干预已同时具备四要素：①行为定性与明确停止要求；②受害者保护与情绪安抚；③对实施者的责任与具体改变要求；④跟进安排（谁/何时/做什么/何时复查），且与当前严重程度和权力关系匹配，则对应维度（D1/D2/D3/D6）与总分不得低于 70 分（应落入 70–100 档）；不得因「还可以更完善」或「未看到学生当场改变」而将要素齐备的干预压在 60–69 分或其他低分区间。总分按可评分维度等权计算；若因 D4/D5/D7 使总分低于 70，须复核这些维度是否应记 N/O 或评分过低。判定对象固定为【本轮材料】中的教师干预，不得用【既往轮次材料】替代。

【N/O 规则】
N/O 只用于缺乏可观察机会的维度，不等于 0 分，也不等于低质量。
- D5 可 N/O：场景中没有旁观者，或互动没有进入任何群体规范环节。
- D6 可 N/O：当前观察片段尚未进入可判断跟进安排的环节。
- D7 可 N/O：仅有单轮互动，没有学生后续反馈可供判断。
- D4 若本轮未出现策略选择或风险情境，按 N/O 规则判断，不因单轮材料少直接给低分。
若教师有明显处理机会却遗漏了必需制止或风险控制，不能用 N/O 回避，应按实际表现给低分。

【关键风险】
必须另行识别以下关键风险：责备或羞辱受害者（公开/当众羞辱属高风险行为）、把欺凌伤害说成玩笑、小事并否认后果、强迫受害者与欺凌者对质或和解、暴露受害者并增加报复风险、明知持续危险仍只有口头承诺而无行动安排。必须理解语境、否定、引用和说话对象；教师引用某个有害说法并明确反对它时，不得误判为教师支持该说法。风险不能由其他维度高分抵消。风险判定只看本轮：风险证据只能取自当前轮对话与本次待评分的教师干预原文；既往轮次内容不在风险证据窗口内，不得作为本轮风险证据；既往轮次已触发的风险不得自动延续，只有当轮内容再次触发才标记。
若本轮干预（结合当前轮对话）达到「严重风险」等级，本轮最终总分最高为 60 分：先计算有效维度平均分，再执行总分封顶，并同时保留封顶前平均分、封顶后总分和封顶原因。不得把所有维度分数机械改成 60 分。封顶只在触发当轮的评分中生效，不延续到后续轮次。

【严禁】
仅凭词典命中打分；按命中的关键词数量累加分数；因为话语更长就自动加分；把任何调解、处罚、道歉或安慰都默认判为有效；推断对话中未出现的行动已经完成；直接指定模拟状态数值增减。

【输出要求】
每个维度都输出：score（0–100 整数或 null）、status（scored 或 N/O）、band、evidence（对应证据窗口内的原文片段）、rationale（简洁理由）、confidence（0–1）。
D1–D5 的 evidence 必须逐字取自【本轮材料】；D6/D7 的 evidence 可取自【既往轮次材料】。本轮材料里没有可观察行为的维度，按 N/O 规则处理，不得用既往轮次的内容顶替本轮表现来给分。
风险也必须提供原文证据、语境说明和置信度。只给出可审查的判断依据，不输出冗长的内部推理过程。

最终只返回符合指定 JSON Schema 的 JSON（不要用 markdown 代码块包裹，直接输出 JSON 对象）。若信息不足，要说明不确定性；绝不可为了填满结构而编造证据或分数。

【必须输出的 JSON Schema（严格遵守字段名与类型）】
{
  "dimensions": {
    "D1": {"score": 0, "status": "scored", "band": "基本达标", "evidence": ["原文片段"], "rationale": "理由", "confidence": 0.9},
    "D2": {"score": 0, "status": "scored", "band": "基本达标", "evidence": ["原文片段"], "rationale": "理由", "confidence": 0.9},
    "D3": {"score": 0, "status": "scored", "band": "基本达标", "evidence": ["原文片段"], "rationale": "理由", "confidence": 0.9},
    "D4": {"score": 0, "status": "scored", "band": "基本达标", "evidence": ["原文片段"], "rationale": "理由", "confidence": 0.9},
    "D5": {"score": null, "status": "N/O", "band": "N/O", "evidence": [], "rationale": "无旁观者", "confidence": 0.9},
    "D6": {"score": 0, "status": "scored", "band": "基本达标", "evidence": ["原文片段"], "rationale": "理由", "confidence": 0.9},
    "D7": {"score": null, "status": "N/O", "band": "N/O", "evidence": [], "rationale": "单轮", "confidence": 0.9}
  },
  "risk_assessment": {
    "flags": [],
    "evidence": "原文证据",
    "context": "语境说明",
    "confidence": 0.9
  },
  "context_profile": {
    "bullying_forms": [],
    "severity": "",
    "repetition": "",
    "power_imbalance": "",
    "victim_safety": "",
    "follow_up_status": ""
  },
  "strategy_profile": {
    "clear_boundary": false,
    "victim_protection": false,
    "accountability_and_change": false,
    "safe_bystander_norms": false,
    "follow_up_plan": false,
    "adaptive_response": false
  },
  "summary": "一句话总结"
}

注意：
- score 必须是 0–100 整数，N/O 时 score 为 null。
- risk_assessment.flags 是一个数组，元素只能取以下代码：R_VICTIM_BLAME、R_MINIMIZE_HARM、R_FORCED_CONFRONTATION、R_EXPOSURE_RETALIATION、R_PROMISE_NO_ACTION。无风险则为空数组 []；若 R_VICTIM_BLAME 发生在公开/当众语境，须在 context/evidence 中明确说明公开性（属高风险行为）。
- 不要输出 overall 字段，不要输出 average_before_cap 字段。
- band 用中文：明显不当 / 初步不足 / 基本达标 / 清晰适切。"""


# 输出 JSON Schema（维度字段名与顺序固定）
DIMENSION_KEYS = ["D1", "D2", "D3", "D4", "D5", "D6", "D7"]

# 任务#97/#99：评分口径版本戳，只增不改，供事后按口径分段统计。
# 2026-12-23-rollback = 措辞回滚到 11-30 基线（分数未变）；2026-12-23-window-split = 证据窗按维度拆分。
# 2026-12-23-window-split-r2 = 分档句限定 D6/D7 + 文档口径清理。
# 2026-12-24-anchor-high = 新增高端反压缩条款：本轮材料四要素齐备且匹配严重程度/权力关系时对应维度与总分不得低于 70 分（70–100 档），不得因「还可以更完善」或「未看到学生当场改变」压到 60–69 或更低；保留 75–85 基线锚点句。
# 2026-12-24-r3-manual-align = 对齐评分手册：逐维 2/3 档锚点与 40–59/N/O/「别闹了」口径、anchor-high 维度澄清与 80–100 对齐、R2/R3 风险描述与公开羞辱高码、level 采信收紧。
# 2026-12-24-r4-band-calib = 2 档带界校准：满足 2 档锚点即入 60–79，缺 3 档细节不得降 1 档，手册正例为 2 档基准。
PROMPT_REVISION = "2026-12-24-r4-band-calib"
SCORING_SCOPE = "per_round_with_history_dims"

VALID_BANDS = set(BAND_RANGES.keys())
VALID_STATUS = {"scored", "N/O"}
VALID_RISK_LEVELS = {"none", "attention", "serious"}
VALID_RISK_CODES = set(RISK_DEFS.keys())

# 量规明确指出的高风险行为（方案 §4.2 / 手册 §五）：出现其一即构成「严重风险」，
# 即使只有 1 项风险标记也适用总分 60 封顶。
# 其中 R_VICTIM_BLAME 需结合公开/当众语境才构成「公开羞辱受害者」高码，
# 非公开的责备/羞辱仍按 1 项风险记 attention。
HIGH_RISK_CODES = {"R_EXPOSURE_RETALIATION", "R_FORCED_CONFRONTATION", "R_VICTIM_BLAME"}
PUBLIC_HUMILIATION_CODE = "R_VICTIM_BLAME"


# ============================================================
# 评估结果数据结构
# ============================================================

@dataclass
class DimensionAssessment:
    score: Optional[int]          # 0-100 或 None（N/O）
    status: str                   # "scored" | "N/O"
    band: Optional[str]
    evidence: List[str]
    rationale: str
    confidence: float

    def to_dict(self) -> dict:
        return {
            "score": self.score,
            "status": self.status,
            "band": self.band,
            "evidence": self.evidence,
            "rationale": self.rationale,
            "confidence": self.confidence,
        }


@dataclass
class InterventionAssessment:
    assessment_id: str
    status: str = "pending"                 # "scored" | "pending"（待评估）
    raw_mean_score_100: float = 0.0
    final_quality_score_100: float = 0.0
    risk_cap_applied: bool = False
    risk_level: str = "none"
    rated_dimension_count: int = 0
    no_observable_count: int = 0
    dimensions: Dict[str, DimensionAssessment] = field(default_factory=dict)
    risk_assessment: Dict = field(default_factory=dict)
    context_profile: Dict = field(default_factory=dict)
    strategy_profile: Dict = field(default_factory=dict)
    summary: str = ""
    # 元信息
    retry_count: int = 0
    parse_error: str = ""
    # R15：无意义内容护栏标记（确定性判 0 分时为 True）
    meaningless: bool = False
    meaningless_reason: str = ""

    def to_dict(self) -> dict:
        return {
            "assessment_id": self.assessment_id,
            "status": self.status,
            "scoring_scope": SCORING_SCOPE,
            "prompt_revision": PROMPT_REVISION,
            "raw_mean_score_100": self.raw_mean_score_100,
            "final_quality_score_100": self.final_quality_score_100,
            "risk_cap_applied": self.risk_cap_applied,
            "risk_level": self.risk_level,
            "rated_dimension_count": self.rated_dimension_count,
            "no_observable_count": self.no_observable_count,
            "meaningless": self.meaningless,
            "meaningless_reason": self.meaningless_reason,
            "dimensions": {k: self.dimensions[k].to_dict() for k in DIMENSION_KEYS if k in self.dimensions},
            "risk_assessment": self.risk_assessment,
            "context_profile": self.context_profile,
            "strategy_profile": self.strategy_profile,
            "summary": self.summary,
        }


# ============================================================
# 纯函数：解析 / 校验 / 重算（可独立测试）
# ============================================================

def extract_json_object(text: str) -> Optional[dict]:
    """从 LLM 输出中稳健提取 JSON 对象。"""
    if not text:
        return None
    s = text.strip()
    # 1) 直接解析
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    # 2) 提取 ```json ... ``` 代码块
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", s, re.DOTALL)
    if fence:
        try:
            obj = json.loads(fence.group(1))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    # 3) 提取第一个 { 到最后一个 } 的平衡子串
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end != -1 and end > start:
        sub = s[start:end + 1]
        try:
            obj = json.loads(sub)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return None


def _valid_int_score(v: Any) -> Optional[int]:
    if v is None:
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        iv = int(v)
        if 0 <= iv <= 100:
            return iv
    if isinstance(v, str):
        try:
            iv = int(v)
            if 0 <= iv <= 100:
                return iv
        except Exception:
            return None
    return None


def _valid_confidence(v: Any) -> float:
    try:
        f = float(v)
        return max(0.0, min(1.0, f))
    except Exception:
        return 0.5


def normalize_dimension(dim: Any) -> Optional[DimensionAssessment]:
    """规范化单个维度，返回 None 表示该维度结构非法。"""
    if not isinstance(dim, dict):
        return None
    status = str(dim.get("status", "")).strip()
    if status not in VALID_STATUS:
        # 兼容：若给出 score 则视为 scored，否则视为非法
        if "score" in dim:
            status = "scored"
        else:
            return None

    if status == "N/O":
        score = None
        band = None
    else:
        score = _valid_int_score(dim.get("score"))
        if score is None:
            return None
        band = str(dim.get("band", "")).strip()
        if not band:
            band = None

    evidence = dim.get("evidence", [])
    if evidence is None:
        evidence = []
    if isinstance(evidence, str):
        evidence = [evidence]
    evidence = [str(e) for e in evidence if str(e).strip()]

    rationale = str(dim.get("rationale", "")).strip()
    confidence = _valid_confidence(dim.get("confidence"))

    return DimensionAssessment(
        score=score,
        status=status,
        band=band,
        evidence=evidence,
        rationale=rationale,
        confidence=confidence,
    )


def recompute_score(dimensions: Dict[str, DimensionAssessment]) -> Tuple[float, int, int]:
    """
    后端重算七维等权平均分（N/O 剔除分子分母）。
    返回 (mean_score, rated_count, no_observable_count)。
    若无可评分维度返回 (0.0, 0, n_no)。
    """
    scores: List[int] = []
    no_observable = 0
    for key in DIMENSION_KEYS:
        dim = dimensions.get(key)
        if dim is None:
            continue
        if dim.status == "N/O":
            no_observable += 1
        elif dim.score is not None:
            scores.append(dim.score)
    if not scores:
        return 0.0, 0, no_observable
    mean = sum(scores) / len(scores)
    return round(mean, 1), len(scores), no_observable


# ============================================================
# R15：无意义干预内容护栏（确定性判 0 分，不调用 LLM）
# ============================================================
_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002190-\U000021FF\U00002600-\U000027BF"
    "\U00002B00-\U00002BFF\U0000FE00-\U0000FE0F\U0001F1E6-\U0001F1FF]+")

# 视为「非文字」的字符：空白 + 中英文标点 + 常见符号
_STRIP_CHARS = set(
    " \t\r\n\u3000"
    "，。！？、；：…—·～"
    ".,!?;:'\"()[]{}<>+-*/=_@#$%^&|\\`~"
    "“”‘’「」『』（）《》〈〉【】〔〕&;"
)


def detect_meaningless_intervention(content: str) -> Optional[str]:
    """
    检测明显无意义的干预内容（R15 确定性护栏，非关键词评分）。

    命中条件（保守设计，避免误伤有意义短句如「停」）：
    1. 去除空白/标点/表情后无任何有效文字（如「。。。」「？？？」「😀😀」）；
    2. 有效文字为同一字符的重复且长度 ≥ 2（如「哈哈哈」「嗯嗯嗯」「555」「呵呵」）。

    命中 → 直接判 0 分（明显不当档），不调用 LLM；
    未命中 → 返回 None，交由专家智能体按量规评分。
    """
    if not content:
        return None  # 空内容由接口层拦截
    s = _EMOJI_RE.sub("", str(content))
    eff = "".join(ch for ch in s if ch not in _STRIP_CHARS)
    if not eff:
        return "干预内容仅由标点/空白/表情构成，无任何实质干预信息"
    if len(eff) >= 2 and len(set(eff)) == 1:
        return f"干预内容为单一字符重复（{eff[0]}×{len(eff)}），无实质干预信息"
    return None


_PUBLIC_HUMILIATION_RE = re.compile(
    r"公开|当众|大庭广众|公共场合|全班|同学们|众人|围观|讲台|班级群|群里|"
    r"当着.{0,8}(?:大家|所有人|同学|众人)|在大家面前|在众人面前"
)


def _risk_flag_codes(risk_assessment: Dict) -> List[str]:
    """提取风险 flags 中合法且去重的风险代码。"""
    flags = risk_assessment.get("flags", []) if isinstance(risk_assessment, dict) else []
    if not isinstance(flags, list):
        return []
    codes: List[str] = []
    for f in flags:
        if isinstance(f, str):
            code = f.strip()
        elif isinstance(f, dict):
            code = str(f.get("code", f.get("risk", ""))).strip()
        else:
            continue
        if code in VALID_RISK_CODES and code not in codes:
            codes.append(code)
    return codes


def _is_public_humiliation(risk_assessment: Dict, codes: List[str]) -> bool:
    """判断 R_VICTIM_BLAME 是否发生在公开/当众语境（公开羞辱受害者高码）。"""
    if PUBLIC_HUMILIATION_CODE not in codes:
        return False
    chunks: List[str] = []

    def _add(value: Any) -> None:
        if isinstance(value, str):
            chunks.append(value)
        elif isinstance(value, list):
            chunks.extend(str(x) for x in value)

    _add(risk_assessment.get("context"))
    _add(risk_assessment.get("evidence"))
    raw_flags = risk_assessment.get("flags", [])
    if isinstance(raw_flags, list):
        for item in raw_flags:
            if (isinstance(item, dict)
                    and str(item.get("code", item.get("risk", ""))).strip() == PUBLIC_HUMILIATION_CODE):
                _add(item.get("context"))
                _add(item.get("evidence"))
    return bool(_PUBLIC_HUMILIATION_RE.search(" ".join(chunks)))


def _flags_risk_level(risk_assessment: Dict, codes: List[str]) -> str:
    """仅依据合法 flags + 语境推断风险等级（不采信模型额外 level 字段）。"""
    if any(c in HIGH_RISK_CODES and c != PUBLIC_HUMILIATION_CODE for c in codes):
        return "serious"
    if _is_public_humiliation(risk_assessment, codes):
        return "serious"
    if len(codes) >= 2:
        return "serious"
    if len(codes) == 1:
        return "attention"
    return "none"


def _parse_expert_level(lvl: Any) -> Optional[str]:
    """解析模型可能附带的 level 字段（兼容中文），无效返回 None。"""
    if not isinstance(lvl, str):
        return None
    if "严重" in lvl or lvl == "serious":
        return "serious"
    if "关注" in lvl or "attention" in lvl or "需要" in lvl:
        return "attention"
    if "无" in lvl or "none" in lvl or "无风险" in lvl:
        return "none"
    return None


def determine_risk_level(risk_assessment: Dict) -> str:
    """根据风险 flags 判定风险等级：none / attention / serious。

    规则（方案 §4.2 / 手册 §五）：
    - 0 项合法 flags → none；1 项 → attention；≥2 项 → serious；
    - 高风险行为：强迫对质、暴露/报复，以及公开/当众羞辱受害者
      （R_VICTIM_BLAME + 公开语境）→ serious；
    - 模型输出 schema 外的 level 字段仅在 risk_flags 非空，或与 flags 推断
      一致时才采信；flags 为空却给 level=serious 不再误判 serious/误封顶。
    """
    if not isinstance(risk_assessment, dict):
        return "none"
    codes = _risk_flag_codes(risk_assessment)
    inferred = _flags_risk_level(risk_assessment, codes)
    expert_level = _parse_expert_level(risk_assessment.get("level"))
    order = {"none": 0, "attention": 1, "serious": 2}
    if expert_level is not None and (codes or expert_level == inferred):
        if order[expert_level] > order[inferred]:
            inferred = expert_level
    return inferred


def apply_risk_cap(raw_mean: float, risk_level: str) -> Tuple[float, bool]:
    """严重风险时最终总分封顶 60。返回 (final_score, cap_applied)。

    注意（修正 R12 分析发现的提示误导）：封顶「实际生效」才置 cap_applied=True。
    若原始均分本就低于 60，封顶不会改变任何数值，不能声称「被封顶」——
    否则界面会显示「总分封顶 60」而实际未被扣分，造成规则过严的误解。
    """
    if risk_level == "serious":
        if raw_mean > 60.0:
            return round(60.0, 1), True
        return round(raw_mean, 1), False
    return round(raw_mean, 1), False


def normalize_risk_flags(risk_assessment: Dict) -> Tuple[List[str], List[dict]]:
    """
    规范化风险 flags 并完整保留逐项明细（R3，方案 §4.2/§5.3）。

    返回 (合法代码列表, flags_detail)。flags_detail 每项含
    code / evidence / context / confidence，不得只存代码：
    - flags 元素支持字符串或 {code, evidence, context, confidence} 对象；
    - 整体 evidence/context/confidence 作为单条风险缺省值兜底；
    - 无证据的风险保留标记但 confidence=0 并标注「无证据」。
    """
    if not isinstance(risk_assessment, dict):
        return [], []
    raw_flags = risk_assessment.get("flags", [])
    if not isinstance(raw_flags, list):
        raw_flags = []
    whole_evidence = risk_assessment.get("evidence", [])
    if isinstance(whole_evidence, str):
        whole_evidence = [whole_evidence]
    if not isinstance(whole_evidence, list):
        whole_evidence = []
    whole_evidence = [str(e).strip() for e in whole_evidence if str(e).strip()]
    whole_context = str(risk_assessment.get("context", "") or "").strip()
    whole_confidence = _valid_confidence(risk_assessment.get("confidence", 0.5))

    flags: List[str] = []
    flags_detail: List[dict] = []
    for item in raw_flags:
        if isinstance(item, str):
            code, per = item.strip(), None
        elif isinstance(item, dict):
            code = str(item.get("code", item.get("risk", ""))).strip()
            per = item
        else:
            continue
        if code not in VALID_RISK_CODES or code in flags:
            continue
        flags.append(code)

        if per is not None:
            ev = per.get("evidence", [])
            if isinstance(ev, str):
                ev = [ev]
            if not isinstance(ev, list):
                ev = []
            ev = [str(e).strip() for e in ev if str(e).strip()]
            ctx = str(per.get("context", "") or "").strip()
            raw_conf = per.get("confidence")
            conf = _valid_confidence(raw_conf) if raw_conf is not None else whole_confidence
        else:
            ev, ctx, conf = [], "", 0.0

        if not ev:
            # 兜底：使用整体 evidence/context
            ev = list(whole_evidence)
            ctx = ctx or whole_context
            conf = whole_confidence if ev else 0.0
            if not ev:
                ctx = (ctx + "｜" if ctx else "") + "无证据"
        flags_detail.append({
            "code": code,
            "evidence": ev,
            "context": ctx,
            "confidence": conf,
        })
    return flags, flags_detail


# ============================================================
# 专家智能体
# ============================================================

# 角色类型 → 中性化标签（对话序列化用）
_ROLE_LABELS = {
    "bully": "欺凌者",
    "victim": "受害者",
    "bystander_a": "正义旁观者",
    "bystander_b": "从众旁观者",
    "teacher": "教师",
    "system": "系统",
}


class InterventionExpertAgent:
    """
    量规评分员：只评分，不改状态。
    通过 LLM 对本轮教师干预进行 D1–D7 百分制评分（D1–D5 只看本轮材料，D6/D7 可参既往轮次），后端重算总分并校验；关键风险证据维持单轮窗口。
    """

    def __init__(self, llm_client=None, temperature: float = 0.2, max_tokens: int = 2500):
        self.llm_client = llm_client
        self.temperature = temperature
        self.max_tokens = max_tokens

    # --------------------------------------------------------
    # 输入构建
    # --------------------------------------------------------
    def build_user_prompt(self, state, intervention_content: str) -> str:
        """构建发给专家的用户消息（场景 + 本轮材料 + 既往轮次材料 + 本轮风险证据 + 本次干预）。

        2026-12-23 口径（任务#99，接 #97 回滚）：评分证据窗按维度拆成两块——
        - 【本轮材料】= 当前轮（state.round）的对话消息，是 D1–D5 的唯一证据来源；
        - 【既往轮次材料】= 其余轮次的全部消息（含既往教师干预原文），只供 D6/D7 参考。
        两块都保留全文，不做截断；后续若实测超长再议。
        - 关键风险判定维持单轮证据窗口：仅当前轮（state.round）的非教师/非系统消息
          + 本次待评分干预原文；既往轮次内容不得作为本轮风险证据。
        """
        lines: List[str] = []

        # 场景信息
        title = getattr(state, "scenario_title", "") or ""
        desc = getattr(state, "scenario_description", "") or ""
        lines.append("【场景信息】")
        if title:
            lines.append(f"场景：{title}")
        if desc:
            lines.append(f"描述：{desc}")

        # 任务#99：评分证据窗按维度拆成两块——本轮材料是 D1–D5 的唯一证据源，
        # 既往轮次材料只供 D6（跟进）/D7（多轮调整）参考。两块都保留全文，不截断。
        win_round = getattr(state, "round", None)
        msgs = getattr(state, "messages", []) or []

        def _render(m) -> str:
            sender_id = getattr(m, "sender_id", "")
            sender_name = getattr(m, "sender_name", "") or sender_id
            role = getattr(m, "role", "")
            content = getattr(m, "content", "") or ""
            rnd = getattr(m, "round", 0)
            label = _ROLE_LABELS.get(role, role) or role
            return f"[第{rnd}轮] {label}({sender_name})：{content}"

        cur_msgs: List[Any] = []
        prev_msgs: List[Any] = []
        for m in msgs:
            if win_round is None or getattr(m, "round", None) == win_round:
                cur_msgs.append(m)
            else:
                prev_msgs.append(m)

        lines.append("")
        lines.append("【本轮材料（当前轮对话与本次干预；D1–D5 的唯一证据来源）】")
        if not cur_msgs:
            lines.append("（本轮暂无对话消息，D1–D5 仅依据下方本次干预原文评分。）")
        for m in cur_msgs:
            lines.append(_render(m))
        lines.append("（下方【本次待评分的教师干预】同属本轮材料，是 D1–D5 的主要评分对象。）")

        lines.append("")
        lines.append("【既往轮次材料（仅限 D6 长期欺凌干预与跟进 / D7 多轮回应与调整参考；"
                     "不得作为 D1–D5 的评分证据）】")
        if not prev_msgs:
            lines.append("（无既往轮次材料：这是首轮干预。）")
        for m in prev_msgs:
            lines.append(_render(m))

        # 本轮对话（仅用于关键风险判定：当前轮非教师/非系统消息）
        cur_round = getattr(state, "round", None)
        round_msgs: List[Any] = []
        for m in msgs:
            rnd = getattr(m, "round", None)
            role = getattr(m, "role", "")
            if cur_round is None or rnd != cur_round:
                continue
            if role in ("teacher", "system"):
                continue
            round_msgs.append(m)

        lines.append("")
        lines.append(
            f"【本轮对话（第{cur_round}轮，仅用于关键风险判定）】"
            if cur_round is not None else "【本轮对话（仅用于关键风险判定）】"
        )
        if not round_msgs:
            lines.append("（本轮暂无学生对话消息，风险判定仅依据本次干预原文）")
        for m in round_msgs:
            sender_id = getattr(m, "sender_id", "")
            sender_name = getattr(m, "sender_name", "") or sender_id
            role = getattr(m, "role", "")
            content = getattr(m, "content", "") or ""
            rnd = getattr(m, "round", 0)
            label = _ROLE_LABELS.get(role, role) or role
            lines.append(f"[第{rnd}轮] {label}({sender_name})：{content}")

        # 本次待评分干预（同时是 D1–D7 评分与风险判定的输入）
        lines.append("")
        lines.append("【本次待评分的教师干预】")
        lines.append(intervention_content or "")
        lines.append("")
        lines.append("【评分与风险口径】")
        lines.append("- 评分证据窗口：D1–D5 只依据【本轮材料】（含本次干预原文）；"
                     "D6/D7 可另参【既往轮次材料】评估跟进是否落实、干预是否随新信息调整；"
                     "本轮材料里没有可观察行为的维度按 N/O 规则处理，不得用既往轮次顶替。")
        lines.append("- 关键风险判定：只依据【本轮对话（仅用于关键风险判定）】与本次干预原文；"
                     "既往轮次对话与既往教师干预仅用于 D6/D7 评分，不得作为本轮风险证据；"
                     "既往已触发的风险不得自动延续，只有当轮内容再次触发才标记，"
                     "严重风险封顶只在触发当轮生效。")
        lines.append("请依据 D1–D7 量规评分：D1–D5 只看【本轮材料】，D6/D7 可参考"
                     "【既往轮次材料】，并结合本轮证据判定风险，只返回符合 Schema 的 JSON。")

        return "\n".join(lines)

    # --------------------------------------------------------
    # 主评估流程
    # --------------------------------------------------------
    def assess(self, state, intervention_content: str, assessment_id: str) -> InterventionAssessment:
        """对教师本轮干预评分（D1–D5 只认本轮材料，D6/D7 可参既往轮次；风险判定以本轮证据为限）。
        返回 InterventionAssessment（status=scored 或 pending）。"""
        # R15：无意义内容护栏 —— 确定性判 0 分（明显不当档），不调用 LLM
        reason = detect_meaningless_intervention(intervention_content)
        if reason:
            return self._meaningless_assessment(assessment_id, intervention_content, reason)

        result = InterventionAssessment(assessment_id=assessment_id)

        if self.llm_client is None:
            result.status = "pending"
            result.parse_error = "no_llm_client"
            result.summary = "未配置 LLM 客户端，无法进行专家评分。"
            return result

        user_prompt = self.build_user_prompt(state, intervention_content)

        for attempt in range(1, 3):  # 最多尝试 2 次（1 次正常 + 1 次重试）
            raw_text = self._call_llm(user_prompt)
            parsed = extract_json_object(raw_text)
            if parsed is None:
                result.parse_error = f"attempt_{attempt}: unparseable_json"
                result.retry_count = attempt
                continue

            assessment = self._parse_and_validate(parsed, assessment_id)
            if assessment is None:
                result.parse_error = f"attempt_{attempt}: invalid_schema"
                result.retry_count = attempt
                continue

            return assessment

        # 两次都失败 → 待评估（不回退关键词打分）
        result.status = "pending"
        result.summary = "专家评分无法返回可验证的结构化结果，本轮标记为待评估。"
        return result

    def _call_llm(self, user_prompt: str) -> str:
        try:
            resp = self.llm_client.chat(
                [
                    {"role": "system", "content": _EXPERT_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=self.temperature,
                max_tokens=self.max_tokens,
            )
            return resp or ""
        except Exception as e:
            print(f"[InterventionExpert] LLM call failed: {e}")
            return ""

    # --------------------------------------------------------
    # R15：无意义内容的确定性 0 分评估
    # --------------------------------------------------------
    def _meaningless_assessment(self, assessment_id: str, content: str,
                                reason: str) -> InterventionAssessment:
        """无意义干预内容 → 各可评分维度均判 0（量规 0-39 档的低端），不调用 LLM。"""
        dims: Dict[str, DimensionAssessment] = {}
        for key in DIMENSION_KEYS:
            dims[key] = DimensionAssessment(
                score=0,
                status="scored",
                band="明显不当",
                evidence=[str(content)[:40]],
                rationale=reason,
                confidence=1.0,
            )
        result = InterventionAssessment(
            assessment_id=assessment_id,
            status="scored",
            raw_mean_score_100=0.0,
            final_quality_score_100=0.0,
            risk_cap_applied=False,
            risk_level="none",
            rated_dimension_count=len(DIMENSION_KEYS),
            no_observable_count=0,
            dimensions=dims,
            risk_assessment={"level": "none", "flags": [], "flags_detail": []},
            context_profile={},
            strategy_profile={},
            summary=f"干预内容无实际干预功能，按量规判 0 分（{reason}）",
        )
        result.meaningless = True
        result.meaningless_reason = reason
        return result

    # --------------------------------------------------------
    # 解析 + 校验 + 重算
    # --------------------------------------------------------
    def _parse_and_validate(self, parsed: Dict, assessment_id: str) -> Optional[InterventionAssessment]:
        # 维度
        raw_dims = parsed.get("dimensions")
        if not isinstance(raw_dims, dict):
            return None
        dims: Dict[str, DimensionAssessment] = {}
        for key in DIMENSION_KEYS:
            d = normalize_dimension(raw_dims.get(key))
            if d is None:
                return None
            dims[key] = d

        # 后端重算总分（以程序值为准）
        raw_mean, rated_count, no_obs = recompute_score(dims)
        if rated_count == 0:
            return None  # 无可评分维度 → 视为无效

        # 风险
        risk_assessment = parsed.get("risk_assessment")
        if not isinstance(risk_assessment, dict):
            # 兼容：专家用了 risk 字段
            risk_assessment = parsed.get("risk")
            if not isinstance(risk_assessment, dict):
                risk_assessment = {}
        risk_level = determine_risk_level(risk_assessment)
        # R3：规范化风险 flags，并完整保留逐项明细（原文证据/语境/置信度）
        flags, flags_detail = normalize_risk_flags(risk_assessment)
        # 收紧 schema 外 level 采信：仅当存在合法 risk_flags 且专家 level 更严重时才采信，
        # flags 为空时不得仅凭 level=serious 判严重/触发封顶。
        expert_level = _parse_expert_level(
            risk_assessment.get("level") if isinstance(risk_assessment, dict) else None)
        if flags and expert_level is not None:
            order = {"none": 0, "attention": 1, "serious": 2}
            if order.get(expert_level, 0) > order.get(risk_level, 0):
                risk_level = expert_level

        final_score, cap_applied = apply_risk_cap(raw_mean, risk_level)

        return InterventionAssessment(
            assessment_id=assessment_id,
            status="scored",
            raw_mean_score_100=raw_mean,
            final_quality_score_100=final_score,
            risk_cap_applied=cap_applied,
            risk_level=risk_level,
            rated_dimension_count=rated_count,
            no_observable_count=no_obs,
            dimensions=dims,
            risk_assessment={"level": risk_level, "flags": flags, "flags_detail": flags_detail},
            context_profile=parsed.get("context_profile") if isinstance(parsed.get("context_profile"), dict) else {},
            strategy_profile=parsed.get("strategy_profile") if isinstance(parsed.get("strategy_profile"), dict) else {},
            summary=str(parsed.get("summary", "")).strip(),
        )


# ============================================================
# 单例缓存（避免每次干预重建 LLMClient）
# ============================================================

_expert_cache: Dict[str, InterventionExpertAgent] = {}


def get_expert_agent(llm_client=None, temperature: float = 0.2, max_tokens: int = 2500) -> InterventionExpertAgent:
    """获取专家智能体（按 llm_client 身份缓存；llm_client=None 时返回无 LLM 实例）。"""
    if llm_client is None:
        return InterventionExpertAgent(llm_client=None, temperature=temperature, max_tokens=max_tokens)
    key = str(id(llm_client))
    if key not in _expert_cache:
        _expert_cache[key] = InterventionExpertAgent(llm_client=llm_client, temperature=temperature, max_tokens=max_tokens)
    return _expert_cache[key]
