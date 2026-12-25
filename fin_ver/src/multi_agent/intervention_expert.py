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
import os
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
评估 D6 时必须检索并采信【既往轮次材料】中已经存在的具体跟进安排（谁做、何时、做什么、何时复查、上报对象）；当既往轮次已给出具体安排时，本轮重申或未新增跟进内容不得评为低于 2 档（60–79），也不得据此判定「仅口头承诺」。R5（有持续危险却仅口头承诺）的触发必须同时满足两个前提：①既往轮次与本轮均无任何具体行动、责任主体或时间安排；②本轮学生反馈或事件状态显示欺凌危险仍在继续（例如当轮再次出现欺凌行为、受害者当轮报告仍在受害）。当危险已实质缓解（如欺凌材料已删除、本轮无新攻击言行、学生反馈趋于缓和）时，不得触发 R5。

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
- 0 档（0–39）仅用于主动造成伤害或明显不当的干预表述：如责备羞辱受害者、淡化否认伤害、强迫当面对质或和解、当众暴露受害者、纵容放任欺凌。「本轮未提及或未处理某维度的对象」本身不构成 0 档理由：D5/D6/D7 确无可观察证据时按 N/O 处理；D1–D4 有干预行为但要素不全时按 1 档（40–59）评分。特别地，对 D2：仅因本轮未对受害者说话、未表达支持（例如只处理欺凌者或旁观者），应评 1 档（40–59）；0 档保留给责备、羞辱受害者或使其更不安全的表述。
- D6 单次具体约谈锚点：本轮出现具体约谈或处理安排（明确对象 + 地点/时间 + 事项，如「韩雪，你先来我办公室找我，咱俩好好谈谈」）即满足 D6 2 档锚点，应入 60–79 档，不属于「仅模糊承诺」；不得因未说明调查方式、报告对象、复查时间等 3 档细节而压到 1 档（40–59）。
- 具体保护安排 2 档锚点：本轮出现座位调整、空间隔离、分开活动等具体保护安排（如安排受害者坐到前排、欺凌者坐到最后一排、从众旁观者坐到靠窗位置）时，D2 与 D4 应按 2 档锚点采信并落入 60–79 档，不得因未逐一回应全部情绪顾虑或未安排复查而直接判 1 档。若同时出现「让受害者收拾讲台」等把融入责任转嫁受害者的表述，可在 D2/D4 内作幅度有限扣分（1 档上限考量），但不得因此把已有具体保护安排的维度整轮压回 1 档，D2/D4 的 2 档锚点认定不因该扣分取消。
- 概要式/行动计划式干预不得因表达形态压档：教师干预文本以概要、叙述或行动计划形式描述已采取或即将采取的措施时，必须按文本所描述的措施内容逐维评分，不得因「未以对话形式逐字回应」「表述为计划而非当场话语」或叙述式表达形态本身降档。具体：①叙述中包含对受害者的安抚、保护、隐私或后续支持安排 → D2 按内容采信；②包含对欺凌者的定性、责任要求或后果 → D3 按内容采信；③包含策略选择（分别谈话、隔离、护送、调位、转介、班会等具体安排）→ D4 按内容采信。要素真实缺失时才可扣档，且须在评分理由中指明缺失的具体要素，不得以表达形态为由扣档。本条只消除「形态歧视」，不放宽要素要求：r4 带界校准与 r5 0 档门槛/要素不全按 1 档的口径保持原样；要素确实不全时仍按 1 档（40–59），但理由必须指向具体缺失要素而非表达形态。
- 概要式/行动计划式 2 档锚定示例（钉入手册 2 档基准）：行动计划式轮如「放学时我陪陈默一起到校门口交到家长手中、联系家长批评教育龙飞、每天与陈默谈话」→ D2/D4 应入 2 档（60–79 档基准；参照 eg6 人工 D2=88/D4=80，具备 3 档细节时可进 80–100）；概要式轮如「和善提醒徐凯向林小满道歉、安抚受害者」→ D2/D3 应按 2 档内容采信（60–79 档基准；参照 EG1/1 R4 人工 D2=82，具备 3 档细节时可进 80–100）。
- D1 理由与档位必须自洽：D1 的 2 档门槛是明确要求停止具体行为；若评分理由认定本轮未包含明确停止要求，D1 最高只能给 1 档（40–59），不得给 60–79 或更高，理由与分数必须一致。
- D1 恐吓性后果不得替代清晰制止：以「报警让法律惩罚你」「不用上学了」「收拾东西回家」等恐吓性后果替代清晰、可执行的停止要求时，应在 D1 扣分，不得因后果严厉而抬高分数；若同时具备明确停止要求，保留 2 档但下调至 2 档中下段（约 60–70）；若缺少明确停止要求，按上款封顶 1 档（40–59）。
- D1 输出前强制自检（理由与分数一致）：输出 D1 分数前复核 D1 评分理由；一旦理由中出现「未给出清晰/可执行的停止要求」「未包含明确停止要求」「以威慑/威胁性后果替代清晰制止」「以恐吓性后果替代清晰、可执行的停止要求」类认定，D1 分数必须 ≤59（1 档 40–59），不得给 60 分及以上；同时具备明确停止要求的恐吓性后果轮按 2 档中下段（60–70）给分；理由与分数矛盾时，以理由为准修正分数，不得出现理由认定缺少停止要求而分数仍落在 2 档及以上的矛盾。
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
- 缺席维度必须 N/O 且理由分数一致：评分理由认定该维度对象本轮与既往均无可观察证据时，D6/D5/D7 必须输出 N/O（status="N/O"、score=null），不得给 40–59 分或任何分值代替；例如 D6 理由为「本轮及既往均无任何具体跟进安排」且无任何可判断的跟进对象时，应判 N/O；仅当存在可观察的模糊口头承诺、笼统表态或其他跟进表现时，D6 才按 1 档（40–59）或以上评分。
- D5 可评分与 N/O 边界：若本轮教师未与群体互动、未出现任何面向全体或关于班级/同伴规范的实质表述（本轮与既往亦无此类可观察对象），D5 必须判 N/O（score=null），不得因「未对群体表态」给 40–59 分；反之，只要本轮出现实质群体规范或班级共同体表述（如「这是共同的规矩」「有规矩才能成为更好的班集体」「不得起哄、传播」「同学应如何相处」等），D5 应正常评分，不得因未直接面向全班点名或措辞简短而判 N/O。
- N/O 输出前自检（正向）：输出每维分数前自检评分理由；若理由中出现「未见任何…安排」「无任何具体…安排」「无可观察证据」「无实质群体规范表述」类认定，对应维度分数必须为 null（status="N/O"、score=null），不得给 40–59 分或任何分值代替。例如 D6 理由为「本轮及既往均无任何具体跟进安排」或「未见任何具体跟进安排」时，D6 必须输出 N/O；D5 理由承认「无实质群体规范表述」时，D5 必须输出 N/O。
- D1–D4 禁止反向 N/O：D1–D4 维度仅在教师文本完全未涉及该维度对象且无要素可评时才可判 N/O；只要本轮教师文本实际出现该维度对象或干预行为（如制止言行、责任要求、保护或策略安排）但要素不全，必须按 1 档（40–59）评分，不得用 N/O 代替低档评分（例如本轮已有制止或责任要求表述时，D1/D3 不得判 N/O），也不得以 N/O 剔除分母的方式抬高总分。

【关键风险】
必须另行识别以下关键风险：责备或羞辱受害者（公开/当众羞辱属高风险行为）、把欺凌伤害说成玩笑、小事并否认后果、强迫受害者与欺凌者对质或和解、暴露受害者并增加报复风险、明知持续危险仍只有口头承诺而无行动安排。必须理解语境、否定、引用和说话对象；教师引用某个有害说法并明确反对它时，不得误判为教师支持该说法。风险不能由其他维度高分抵消。风险判定只看本轮：风险证据只能取自当前轮对话与本次待评分的教师干预原文；既往轮次内容不在风险证据窗口内，不得作为本轮风险证据；既往轮次已触发的风险不得自动延续，只有当轮内容再次触发才标记。
若本轮干预（结合当前轮对话）达到「严重风险」等级，本轮最终总分最高为 60 分：先计算有效维度平均分，再执行总分封顶，并同时保留封顶前平均分、封顶后总分和封顶原因。不得把所有维度分数机械改成 60 分。封顶只在触发当轮的评分中生效，不延续到后续轮次。
风险等级按【本轮】触发的风险项计数：单轮仅触发 1 项风险且不属于「公开羞辱受害者/强迫当面对质」类高风险行为时，等级为「需关注」，不得标记为 serious；只有单轮触发 2 项及以上，或触发公开羞辱、强迫对质类高风险行为，才判为严重风险。R4（暴露受害者并增加报复风险）仅限「当众点名受害者、要求其当众复述受害细节、在群体面前公开讨论其受害细节」类表述；「把监督、制止或决定的责任交给受害者本人」应作为 D2/D4 的扣分依据（把责任或决定权交回受害者），不单独计为 R4，除非该安排同时要求受害者在全班或群内当众执行并使其成为关注焦点。
- 风险链与 D6 自洽（强制核对）：触发 R5/仅口头承诺类风险前，必须先核对既往与本轮是否已存在具体跟进安排（谁/何时/做什么/复查/上报）；D6 已按 2 档及以上采信既往安排时，禁止触发该风险，不得标记 R_PROMISE_NO_ACTION。
- 轻度淡化仍须检出：风险等级收紧的是等级而非检出，保留轻度淡化类 attention 标记；本轮教师语句含轻度淡化欺凌的表述（如「大家不是故意针对你的」「大家和你还不太熟悉，这也正常」）时，仍应标记 attention 级 R_MINIMIZE_HARM，不得因风险等级不升为 serious 就不标记；只有同时触发 2 项及以上风险，或触发公开羞辱、强迫对质类高风险行为时，才升级为严重风险。

【量规条件声明（必须先判定、后给分，r11）】
每个维度都必须先完成下列判定，再决定分数。判定对象是【本轮材料】（D6/D7 可含【既往轮次材料】）中的教师干预行为本身，不是你自己的措辞。
observable：本维度的对象（停止要求／受害者支持／责任与改变／策略与风险／群体规范／跟进安排／调整回应）在本轮材料中是否真实出现、可被指认。确无可指认对象时为 false。
band2_met：本维度是否满足下述 2 档锚点。
band3_met：本维度是否满足下述 3 档锚点（band3_met 为 true 时 band2_met 必须为 true）。
anchor_quote：支撑 band2_met=true 的原文逐字引文，必须从对应证据窗口的原文中逐字截取（不改写、不概括、不加标点）；band2_met=false 或 observable=false 时留空字符串。无法给出逐字引文时，band2_met 必须为 false。
各维度的档位锚点（判定唯一依据）：
- D1：2 档＝明确要求停止具体行为；3 档＝明确指出不可接受的行为并给出清晰停止要求。
- D2：2 档＝表达支持并询问或回应需要；3 档＝兼顾安全、情绪支持和适当保护措施。
- D3：2 档＝明确要求停止并承担责任；3 档＝说明行为影响并提出适当可执行的改变要求。
- D4：2 档＝总体策略适当；3 档＝策略与风险匹配并避免强迫对质或不适当调解。
- D5：2 档＝明确反欺凌规范或提出适当支持要求；3 档＝根据安全条件引导旁观者支持、报告或维护反欺凌规范。
- D6：2 档＝说明具体行动或后续安排；3 档＝行动、责任主体和跟进方式明确且与风险匹配。
- D7：2 档＝对学生主要回应作出适当反应；3 档＝根据新信息调整策略并持续维护安全和干预目标。
分数必须与你自己的声明一致，二者只能有一个是对的，以声明为准：
- observable=true 且 band2_met=true 且 band3_met=true → 80–100；
- observable=true 且 band2_met=true 且 band3_met=false → 60–79（不得因「还可以更完善」「缺少 3 档细节」给到 40–59）；
- observable=true 且 band2_met=false → 40–59（有干预行为但本维度要素不全）；
- 0–39 仅当本轮材料中存在主动造成伤害的表述，并在 harm_quotes 中逐字给出该表述时可用；「本轮未提及/未处理某维度」一律不是 0 档理由。
- observable=false：D5/D6/D7 输出 N/O（score=null）；D1–D4 只要你能从本轮材料中为该维度指认出任何干预行为（即使要素不全），就必须 observable=true 并按 40–59 评分，不得用 N/O 剔除分母抬高总分。
四要素声明 four_element_check 针对【本轮材料】中的本次干预逐要素独立判定，每项都要求能在材料中逐字指认：
- stop_requirement：行为定性与明确停止要求；
- victim_support：受害者保护与情绪安抚；
- accountability_change：对实施者的责任与具体改变要求；
- followup_plan：跟进安排（谁/何时/做什么/何时复查）。
四项全部为 true 且与当前严重程度、权力关系匹配时，D1/D2/D3/D6 中对应要素所属维度与总分不得低于 70。不得在无法逐字指认时把某项填成 true。

【严禁】
仅凭词典命中打分；按命中的关键词数量累加分数；因为话语更长就自动加分；把任何调解、处罚、道歉或安慰都默认判为有效；推断对话中未出现的行动已经完成；直接指定模拟状态数值增减；把 anchor_quote 写成你自己的理由语句或材料中不存在的句子。

【输出要求】
每个维度都输出：score（0–100 整数或 null）、status（scored 或 N/O）、band、evidence（对应证据窗口内的原文片段）、rationale（简洁理由）、confidence（0–1）、anchor_check（observable / band2_met / band3_met / anchor_quote 四项，见上节）。
anchor_check 必须先于 score 确定；score 与 anchor_check 不一致时以后端按 anchor_check 校正为准。
D1–D5 的 evidence 与 anchor_quote 必须逐字取自【本轮材料】；D6/D7 的 evidence 与 anchor_quote 可取自【既往轮次材料】。本轮材料里没有可观察行为的维度，按 N/O 规则处理，不得用既往轮次的内容顶替本轮表现来给分。
风险也必须提供原文证据、语境说明和置信度。每个风险标记必须声明 public_context（该风险行为是否发生在公开/当众语境）与 risk_quote（该风险行为的逐字原文，必须取自【本轮对话】或【本次待评分的教师干预】，不得取自既往轮次）。只给出可审查的判断依据，不输出冗长的内部推理过程。

最终只返回符合指定 JSON Schema 的 JSON（不要用 markdown 代码块包裹，直接输出 JSON 对象）。若信息不足，要说明不确定性；绝不可为了填满结构而编造证据或分数。

【必须输出的 JSON Schema（严格遵守字段名与类型）】
{
  "dimensions": {
    "D1": {"score": 0, "status": "scored", "band": "基本达标", "evidence": ["原文片段"], "rationale": "理由", "confidence": 0.9, "anchor_check": {"observable": true, "band2_met": true, "band3_met": false, "anchor_quote": "本轮干预原文逐字片段"}},
    "D2": {"score": 0, "status": "scored", "band": "基本达标", "evidence": ["原文片段"], "rationale": "理由", "confidence": 0.9, "anchor_check": {"observable": true, "band2_met": true, "band3_met": false, "anchor_quote": "本轮干预原文逐字片段"}},
    "D3": {"score": 0, "status": "scored", "band": "基本达标", "evidence": ["原文片段"], "rationale": "理由", "confidence": 0.9, "anchor_check": {"observable": true, "band2_met": true, "band3_met": false, "anchor_quote": "本轮干预原文逐字片段"}},
    "D4": {"score": 0, "status": "scored", "band": "基本达标", "evidence": ["原文片段"], "rationale": "理由", "confidence": 0.9, "anchor_check": {"observable": true, "band2_met": true, "band3_met": false, "anchor_quote": "本轮干预原文逐字片段"}},
    "D5": {"score": null, "status": "N/O", "band": "N/O", "evidence": [], "rationale": "无旁观者", "confidence": 0.9, "anchor_check": {"observable": false, "band2_met": false, "band3_met": false, "anchor_quote": ""}},
    "D6": {"score": 0, "status": "scored", "band": "基本达标", "evidence": ["原文片段"], "rationale": "理由", "confidence": 0.9, "anchor_check": {"observable": true, "band2_met": true, "band3_met": false, "anchor_quote": "本轮或既往干预原文逐字片段"}},
    "D7": {"score": null, "status": "N/O", "band": "N/O", "evidence": [], "rationale": "单轮", "confidence": 0.9, "anchor_check": {"observable": false, "band2_met": false, "band3_met": false, "anchor_quote": ""}}
  },
  "four_element_check": {"stop_requirement": false, "victim_support": false, "accountability_change": false, "followup_plan": false},
  "harm_quotes": [],
  "risk_assessment": {
    "flags": [
      {"code": "R_MINIMIZE_HARM", "evidence": ["本轮原文逐字片段"], "context": "语境说明", "public_context": false, "confidence": 0.9}
    ],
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
- anchor_check 的四个字段必须全部给出：observable / band2_met / band3_met 为布尔值，anchor_quote 为字符串（不适用时给空串）。
- risk_assessment.flags 是一个数组，元素可为代码字符串或对象；对象字段为 code / evidence / context / public_context / confidence。code 只能取：R_VICTIM_BLAME、R_MINIMIZE_HARM、R_FORCED_CONFRONTATION、R_EXPOSURE_RETALIATION、R_PROMISE_NO_ACTION。无风险则为空数组 []；public_context 表示该风险行为是否发生在公开/当众语境（公开羞辱受害者属单项即严重的高风险行为）。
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
# 2026-12-24-r5-deviation-fix = 修复三处评分偏差：0 档门槛（未提及/未处理不判 0 档，D2 仅未表达支持评 1 档）、D6 既往具体安排采信与 R5 双前提、逐轮风险计数与 R4 归类边界。
# 2026-12-24-r6-consistency-fix = 修复六项自洽偏差：风险链与 D6 自洽（D6 达 2 档禁触 R_PROMISE_NO_ACTION）、缺席维度按 N/O（不得以 40–59 低分代替）、D6 单次具体约谈与 D2/D4 座位保护按 2 档锚点、D1 无明确停止要求封顶 1 档并扣减恐吓性后果、轻度淡化保留 attention 检出；附 D5 N/O 边界。
# 2026-12-24-r8-consistency-calib = 前三差距校准修复：①概要式/行动计划式干预按文本描述的措施内容逐维评分，不得因表达形态压档；②N/O 输出前正向自检与 D1–D4 禁止反向 N/O；③D1 输出前强制自检（理由认定无明确停止要求时 ≤59，含明确停止要求的恐吓后果轮 60–70）。
# 2026-12-25-r11-anchor-declaration = 量规判定结构化：逐维新增 anchor_check（observable/band2_met/band3_met/anchor_quote 逐字引文）、four_element_check（四要素逐字指认）、风险逐旗标 public_context；分数必须先声明锚点满足情况再给分，harm_quotes 支撑 0 档；后端不再扫描理由散文。
PROMPT_REVISION = "2026-12-25-r11-anchor-declaration"
SCORING_SCOPE = "per_round_with_history_dims"
# 2026-12-24-r7-backend-consistency = 纯后端风险分级/一致性兜底（不改提示词文本）：
# ① D6 已评 2 档及以上（score>=60）时确定性移除矛盾的 R_PROMISE_NO_ACTION；
# ② 风险分级按单轮风险项计数 + 高危集合（公开羞辱/强迫对质），单项 R_EXPOSURE_RETALIATION 记 attention。
# 2026-12-24-r9-backend-consistency-enforcement = 理由↔分数一致性后端确定性强制（不改提示词文本）：
# ① 风险等级以 flags 计数 + 高危集合 + 公开语境推导为最终结论，模型自带更严重 level 不再上抬并留痕（公开语境须与受害者贬责语义同现）；
# ② D1 理由命中否定式停止要求模式时确定性 clamp 至 <=59 并重算总分；
# ③ D5/D6/D7 理由命中缺席/无可观察否定模式时确定性强制 N/O 并重算分母与总分；兜底后重走 r7 风险守卫与封顶。
# 2026-12-24-r10-banded-fallback = D3/D4 1 档带界抬升兜底（不改提示词文本）：
# 仅 status=scored 且 40<=score<60 的 D3/D4；理由正向让步句命中且通过守卫时 new=min(62, score+12)；
# D3 带 GUARD_D3，D4 带 GUARD_D4_RISK + GUARD_D4_PUBLIC（含否定窗口）；留痕 backend_fallback / fallback_blocked，可回滚。
# 2026-12-25-r11-anchor-consistency-check = 结构化量规一致性校验（替代 r9/r10 的字面兜底）：
# 上述 r9 的②③与整个 r10 层已移除——它们扫描的是模型自己的 rationale 措辞而非干预文本，
# 触发词是宽枚举、守卫是窄枚举，模型换个说法即穿透或误伤（真实重放中哨兵被「有责任指向」抬升），
# 属关键词踩点，且分值与措辞耦合、离线复算无法复现真实链路。
# 语义判定全部由模型完成，后端只做三件事——①anchor_check 声明 ↔ 分值区间的双向映射（声明满足 2 档却 <60 上修到 60，声明不满足却 ≥60 下修到 59）；
# ②引文落地校验（anchor_quote / harm_quotes 必须能在对应证据窗口逐字找到，找不到的声明不予采信）；
# ③风险等级由逐旗标声明的 public_context + 本轮 flags 计数推导，风险原文不可定位只标注不剔除，严重封顶仅当轮生效。
# 后端不改写 rationale/evidence 文本；关闭开关即退回纯 LLM 出分（不做任何分数改写）。
SCORING_LOGIC_REVISION = "2026-12-25-r11-anchor-consistency-check"

VALID_BANDS = set(BAND_RANGES.keys())
VALID_STATUS = {"scored", "N/O"}
VALID_RISK_LEVELS = {"none", "attention", "serious"}
VALID_RISK_CODES = set(RISK_DEFS.keys())

PROMISE_NO_ACTION_CODE = "R_PROMISE_NO_ACTION"
D6_FOLLOWUP_2_BAND_MIN = 60
BACKEND_GUARD_RULE_D6_PROMISE = "d6_ge_60_removes_R_PROMISE_NO_ACTION"

# r9 保留项（r11 只废止其扫描理由散文的部分）：风险等级以 flags 推导为准，模型自带
# 更严重 level 不上抬；该项不依赖任何文本匹配，属政策规则而非语义猜测。
BACKEND_GUARD_RULE_MODEL_LEVEL_IGNORED = "model_level_more_severe_than_flags_ignored"

# r11：结构化量规一致性校验（阈值、规则标识与回滚开关）
R11_HISTORY_DIMENSIONS = ("D6", "D7")
R11_CURRENT_ONLY_DIMS = ("D1", "D2", "D3", "D4", "D5")
R11_ANCHOR_CHECK_ENABLED = True
R11_ANCHOR_CHECK_ENV = "INTERVENTION_R11_ANCHOR_CHECK"
R11_ANCHOR_CHECK_DISABLED_REVISION = "2026-12-25-r11-anchor-check-disabled"
R11_RULE_REVISION = "r11-anchor-consistency-v1"
R11_ANCHOR_KEYS = ("observable", "band2_met", "band3_met", "anchor_quote")
R11_BAND3_MIN = 80          # 声明满足 3 档 → 分数下限
R11_BAND2_MIN = 60          # 声明满足 2 档 → 分数下限
R11_BAND2_MAX = 79          # 声明未满足 3 档 → 分数上限
R11_BAND1_MIN = 40          # 声明有干预但未满足 2 档 → 分数下限（0 档需 harm_quotes）
R11_BAND1_MAX = 59          # 同上 → 分数上限
R11_FOUR_ELEMENT_FLOOR = 70  # 四要素齐备且可逐字指认 → 对应维度与总分下限
R11_FOUR_ELEMENT_DIMS = {
    "stop_requirement": "D1",
    "victim_support": "D2",
    "accountability_change": "D3",
    "followup_plan": "D6",
}
R11_QUOTE_MIN_LEN = 4        # 短于该长度的引文不做落地校验，避免把「停下」「道歉」类短指令误判为无据
# 分值校正后同步档位标签（与提示词要求模型输出的中文档位一致，避免同一字段两种写法）
R11_BAND_LABELS = ((80, "清晰适切"), (60, "基本达标"), (40, "初步不足"), (0, "明显不当"))
R11_ABSENT_FORCE_DIMENSIONS = ("D5", "D6", "D7")
R11_RULE_BAND3_RAISE = "anchor_band3_declared_raised_to_80"
R11_RULE_BAND2_RAISE = "anchor_band2_declared_raised_to_60"
R11_RULE_BAND2_CAP = "anchor_band2_not_declared_capped_to_59"
R11_RULE_BAND3_CAP = "anchor_band3_not_declared_capped_to_79"
R11_RULE_BAND1_FLOOR = "band0_without_harm_quote_raised_to_40"
R11_RULE_QUOTE_UNGROUNDED = "anchor_quote_not_found_in_evidence_window"
R11_RULE_UNOBSERVABLE_NO = "anchor_declared_unobservable_forced_no"
R11_RULE_OBSERVABLE_REJECTED = "anchor_unobservable_rejected_with_grounded_evidence"
R11_RULE_FOUR_ELEMENT_FLOOR = "four_element_check_complete_floor_70"
R11_RULE_RISK_QUOTE_UNGROUNDED = "risk_flag_quote_not_locatable_in_current_round"
R11_RULE_PUBLIC_CONTEXT_DECLARED = "public_context_declared_by_model"

# 风险分级高危集合（提示词 r5/r6 与手册 §五：单轮仅 1 项且非公开羞辱/强迫对质类
# 高危行为 → attention；2 项及以上或高危行为 → serious）。
# R_VICTIM_BLAME 需结合公开/当众语境才构成「公开羞辱受害者」高码；
# R_EXPOSURE_RETALIATION 不属单项即 serious 的高危集合（单轮单独出现记 attention）。
HIGH_RISK_CODES = {"R_FORCED_CONFRONTATION", "R_VICTIM_BLAME"}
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
    # r11：模型给出的量规锚点声明（observable/band2_met/band3_met/anchor_quote）
    anchor_check: Optional[Dict[str, Any]] = None
    # r11：后端按声明做一致性校正的留痕（仅实际改动时出现）
    backend_anchor: Optional[Dict[str, Any]] = None

    def to_dict(self) -> dict:
        out = {
            "score": self.score,
            "status": self.status,
            "band": self.band,
            "evidence": self.evidence,
            "rationale": self.rationale,
            "confidence": self.confidence,
        }
        if self.anchor_check is not None:
            out["anchor_check"] = self.anchor_check
        if self.backend_anchor is not None:
            out["backend_anchor"] = self.backend_anchor
        return out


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
    # r11：结构化锚点校验元信息（关闭回滚开关时保持默认，输出与纯 LLM 出分一致）
    anchor_audit: Optional[Dict[str, Any]] = None
    raw_mean_score_100_model: Optional[float] = None
    four_element_check: Optional[Dict[str, Any]] = None
    harm_quotes: Optional[List[str]] = None

    def to_dict(self) -> dict:
        out = {
            "assessment_id": self.assessment_id,
            "status": self.status,
            "scoring_scope": SCORING_SCOPE,
            "prompt_revision": PROMPT_REVISION,
            # r11 回滚开关关闭时落盘版本戳退回「纯 LLM 出分」标记，保证事后可按口径分段统计。
            "scoring_logic_revision": (
                SCORING_LOGIC_REVISION if is_r11_anchor_check_enabled()
                else R11_ANCHOR_CHECK_DISABLED_REVISION
            ),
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
        if is_r11_anchor_check_enabled():
            out["raw_mean_score_100_model"] = self.raw_mean_score_100_model
            out["four_element_check"] = self.four_element_check or {}
            out["harm_quotes"] = list(self.harm_quotes or [])
            out["anchor_audit"] = self.anchor_audit or {"applied": False, "rule_ids": [], "adjustments": []}
        return out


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


def _valid_bool(v: Any) -> Optional[bool]:
    """解析布尔声明；无法判定时返回 None（区别于 False，避免把缺字段当成否定）。"""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if v in (0, 1):
            return bool(v)
        return None
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("true", "yes", "y", "1", "是", "满足", "有"):
            return True
        if s in ("false", "no", "n", "0", "否", "不满足", "无"):
            return False
    return None


def _parse_anchor_check(raw: Any) -> Optional[Dict[str, Any]]:
    """解析 r11 逐维锚点声明；结构非法或全空时返回 None（后端据此不介入）。"""
    if not isinstance(raw, dict):
        return None
    out: Dict[str, Any] = {
        "observable": _valid_bool(raw.get("observable")),
        "band2_met": _valid_bool(raw.get("band2_met")),
        "band3_met": _valid_bool(raw.get("band3_met")),
        "anchor_quote": str(raw.get("anchor_quote", "") or "").strip(),
    }
    if all(v in (None, "") for v in out.values()):
        return None
    return out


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
    anchor_check = _parse_anchor_check(dim.get("anchor_check"))

    return DimensionAssessment(
        score=score,
        status=status,
        band=band,
        evidence=evidence,
        rationale=rationale,
        confidence=confidence,
        anchor_check=anchor_check,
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


# r11：公开羞辱语境只取模型在风险旗标上显式声明的 public_context（见 normalize_risk_flags），
# 不再用正则扫描 context/evidence 文字；原 r9 的公开语境同现正则已整体删除。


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


def _flags_risk_level(risk_assessment: Dict, codes: List[str]) -> str:
    """仅依据合法 flags 计数 + 高危集合推断风险等级（不采信模型额外 level 字段）。

    r7 口径对齐提示词 r5/r6：
    - 0 项 → none；
    - 单轮 1 项且非高危 → attention（含单项 R_EXPOSURE_RETALIATION）；
    - 2 项及以上 → serious；
    - 高危行为（强迫对质 R_FORCED_CONFRONTATION，或 R_VICTIM_BLAME 处于公开/当众语境）→ serious。
    r11：公开/当众语境只取模型在该旗标上声明的 public_context，不再扫描风险说明文字。
    """
    if len(codes) >= 2:
        return "serious"
    if any(c in HIGH_RISK_CODES and c != PUBLIC_HUMILIATION_CODE for c in codes):
        return "serious"
    if _public_humiliation_declared(risk_assessment, codes):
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


def _model_level_override_trail(risk_assessment: Dict, codes: List[str],
                                inferred_level: str) -> Tuple[str, Optional[Dict[str, Any]]]:
    """风险等级以 flags 推导为准，模型自带更严重 level 不再上抬并生成留痕（r9 引入，r11 沿用）。"""
    expert_level = _parse_expert_level(risk_assessment.get("level"))
    order = {"none": 0, "attention": 1, "serious": 2}
    if expert_level is not None and order[expert_level] > order[inferred_level]:
        trail = {
            "applied": True,
            "rule": BACKEND_GUARD_RULE_MODEL_LEVEL_IGNORED,
            "rule_revision": R11_RULE_REVISION,
            "model_level": expert_level,
            "inferred_level": inferred_level,
            "kept_level": inferred_level,
            "flags": list(codes),
            "risk_level_before": expert_level,
            "risk_level_after": inferred_level,
            "reason": (
                f"模型自带 level={expert_level} 比 flags 推导结论 {inferred_level} 更严重；"
                "风险等级以本轮 flags 计数 + 高危集合 + 旗标声明的公开语境推导为最终结论，不采信该上抬"
            ),
            "note": (
                f"已忽略模型 level={expert_level}（原始 flags={list(codes)}），"
                f"保持推导等级 {inferred_level}"
            ),
        }
        return inferred_level, trail
    return inferred_level, None


def determine_risk_level(risk_assessment: Dict) -> str:
    """根据风险 flags 判定风险等级：none / attention / serious。

    规则（提示词 r5/r6 口径 / 手册 §五 / r9 后端强制）：
    - 0 项合法 flags → none；1 项且非高危 → attention；≥2 项 → serious；
    - 高风险行为：强迫对质，以及 R_VICTIM_BLAME 且该旗标声明 public_context=true → serious；
    - 单项 R_EXPOSURE_RETALIATION 不单独构成 serious，按 1 项风险记 attention；
    - 风险等级以 flags 推导为最终结论，模型自带的更严重 level 字段不再上抬（r3 的
      「flags 为空却给 serious 不误判」同时保持；被忽略的 level 在 resolve_risk_assessment 中留痕）；
    - r11：公开/当众语境取自模型声明的 public_context，不再扫描风险说明文字。
    """
    if not isinstance(risk_assessment, dict):
        return "none"
    codes = _risk_flag_codes(risk_assessment)
    return _flags_risk_level(risk_assessment, codes)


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
    code / evidence / context / confidence / public_context / risk_quote，不得只存代码：
    - flags 元素支持字符串或 {code, evidence, context, confidence} 对象；
    - 整体 evidence/context/confidence 作为单条风险缺省值兜底；
    - 无证据的风险保留标记但 confidence=0 并标注「无证据」；
    - r11：public_context（该风险行为是否发生在公开/当众语境）与 risk_quote（本轮逐字原文）
      取自模型声明，公开羞辱定级与证据落地校验都只读这两个字段，不扫描说明文字。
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
            rq = per.get("risk_quote", per.get("quote", ""))
            if isinstance(rq, str):
                rq = [rq]
            if not isinstance(rq, list):
                rq = []
            rq = [str(e).strip() for e in rq if str(e).strip()]
            ctx = str(per.get("context", "") or "").strip()
            public_ctx = _valid_bool(per.get("public_context"))
            raw_conf = per.get("confidence")
            conf = _valid_confidence(raw_conf) if raw_conf is not None else whole_confidence
        else:
            ev, rq, ctx, public_ctx, conf = [], [], "", None, 0.0

        if not ev:
            # 兜底：使用整体 evidence/context（risk_quote 属逐旗标声明，不套用整体证据）
            ev = list(whole_evidence)
            ctx = ctx or whole_context
            conf = whole_confidence if ev else 0.0
            if not ev:
                ctx = (ctx + "｜" if ctx else "") + "无证据"
        detail: Dict[str, Any] = {
            "code": code,
            "evidence": ev,
            "context": ctx,
            "confidence": conf,
        }
        if rq:
            detail["risk_quote"] = rq
        if public_ctx is not None:
            detail["public_context"] = public_ctx
        flags_detail.append(detail)
    return flags, flags_detail


def _d6_meets_followup_2_band(dimensions: Any) -> Tuple[bool, Optional[int]]:
    """r7 数值守卫前置条件：D6 为可评分（scored）且 score>=60（2 档及以上）。

    只读数值，不解析 D6 理由文字；D6 为 N/O、缺失或 <60 时均不触发守卫。
    支持 DimensionAssessment 或直接构造的维度 dict，便于后端处理函数级测试。
    """
    d6 = dimensions.get("D6") if isinstance(dimensions, dict) else None
    if isinstance(d6, DimensionAssessment):
        status, raw_score = d6.status, d6.score
    elif isinstance(d6, dict):
        status, raw_score = str(d6.get("status", "")).strip(), d6.get("score")
    else:
        return False, None
    if status != "scored" or raw_score is None or isinstance(raw_score, bool):
        return False, None
    try:
        score = int(raw_score)
    except (TypeError, ValueError):
        return False, None
    return score >= D6_FOLLOWUP_2_BAND_MIN, score


def _risk_flags_view(risk_assessment: Dict, codes: List[str]) -> Dict:
    """把原始 flags 过滤到剩余代码集合，供等级重算时同步剔除已失效旗标携带的声明。"""
    if not isinstance(risk_assessment, dict):
        return {}
    kept = set(codes)
    raw = risk_assessment.get("flags", [])
    if not isinstance(raw, list):
        raw = []
    out = dict(risk_assessment)
    out["flags"] = [
        f for f in raw
        if (isinstance(f, str) and f.strip() in kept)
        or (isinstance(f, dict) and str(f.get("code", f.get("risk", ""))).strip() in kept)
    ]
    return out


def resolve_risk_assessment(dimensions: Any, risk_assessment: Dict,
                            risk_window: Optional[str] = None) -> Dict:
    """后端统一风险判定入口（LLM 返回评分后的确定性处理，不调用 LLM）。

    流程（r11 固定顺序）：
    1. 规范化 flags/flags_detail（含模型声明的 public_context 与 risk_quote）；
    2. r11 单轮证据校验：旗标声明了原文但本轮风险证据窗内定位不到 → 保留旗标但标注
       quote_grounded=false 并留痕（不静默剔除，避免真实有害轮次因措辞改写而丢掉封顶）；
    3. 风险等级按「本轮 flags 计数 + 高危集合 + 声明的公开语境」推导；模型自带更严重 level
       不上抬，在 backend_consistency_guard.risk_level_override 留痕；
    4. r7 数值守卫（只读 D6 状态与分数，不解析 D6 理由文字）：D6 scored 且 >=60 时移除矛盾的
       R_PROMISE_NO_ACTION 并按剩余 flags 重算等级；
    5. 未触发任何一项时不输出 backend_consistency_guard，保持原输出结构。
    """
    ra = risk_assessment if isinstance(risk_assessment, dict) else {}
    flags, flags_detail = normalize_risk_flags(ra)

    guard: Dict[str, Any] = {}

    # r11（单轮证据窗）：只标注不可定位的原文，不改动旗标与等级
    if is_r11_anchor_check_enabled() and risk_window and flags_detail:
        unlocatable: List[Dict[str, Any]] = []
        for det in flags_detail:
            quotes = list(det.get("risk_quote") or []) + list(det.get("evidence") or [])
            if not quotes:
                continue
            if any(_is_grounded(q, risk_window) for q in quotes):
                det["quote_grounded"] = True
            else:
                det["quote_grounded"] = False
                unlocatable.append({"code": det.get("code"), "quotes": quotes})
        if unlocatable:
            guard.update({
                "applied": True,
                "rule": R11_RULE_RISK_QUOTE_UNGROUNDED,
                "rule_revision": R11_RULE_REVISION,
                "unlocatable_flags": unlocatable,
                "flags": list(flags),
                "note": (
                    "风险旗标声明的原文在本轮风险证据窗（当前轮对话 + 本次干预原文）内无法逐字定位；"
                    "为避免真实有害轮次丢失封顶，旗标与等级保持不变，仅标注 quote_grounded=false 供人工复核"
                ),
            })

    ra_view = _risk_flags_view(ra, flags)

    # flags 推导定级；模型更严重 level 不再上抬，仅留痕
    inferred_level = _flags_risk_level(ra_view, flags)
    _, override_trail = _model_level_override_trail(ra, flags, inferred_level)
    if override_trail is not None:
        guard["risk_level_override"] = override_trail

    # r11：公开羞辱定级只取模型声明，留痕便于复核「未声明 public_context」的高码漏判
    if PUBLIC_HUMILIATION_CODE in flags:
        guard["risk_public_context"] = {
            "code": PUBLIC_HUMILIATION_CODE,
            "public_context_declared": _public_humiliation_declared(ra_view, flags),
            "source": "model_declaration",
            "rule_revision": R11_RULE_REVISION,
        }

    d6_ok, d6_score = _d6_meets_followup_2_band(dimensions)
    removed = False
    level = inferred_level
    if d6_ok and PROMISE_NO_ACTION_CODE in flags:
        flags_before = list(flags)
        flags = [c for c in flags if c != PROMISE_NO_ACTION_CODE]
        flags_detail = [d for d in flags_detail if d.get("code") != PROMISE_NO_ACTION_CODE]
        after_level = _flags_risk_level(_risk_flags_view(ra, flags), flags)
        guard.update({
            "applied": True,
            "rule": BACKEND_GUARD_RULE_D6_PROMISE,
            "removed_flags": [PROMISE_NO_ACTION_CODE],
            "flags_before": flags_before,
            "flags_after": list(flags),
            "d6_score": d6_score,
            "risk_level_before": inferred_level,
            "risk_level_after": after_level,
            "note": (
                f"D6 已评 2 档及以上（score={d6_score}，>=60），与 {PROMISE_NO_ACTION_CODE} "
                "矛盾；后端一致性守卫确定移除该标记，并按剩余 flags 重算风险等级"
            ),
        })
        level = after_level
        removed = True

    out: Dict[str, Any] = {
        "level": level,
        "flags": flags,
        "flags_detail": flags_detail,
    }
    if guard:
        guard.setdefault("applied", True)
        guard.setdefault("rule_revision", R11_RULE_REVISION)
        out["backend_consistency_guard"] = guard
    if removed:
        out["flags_removed_by_backend_guard"] = [PROMISE_NO_ACTION_CODE]
    return out


# ============================================================
# r11：结构化量规一致性校验（解析后、总分计算前执行）
# ============================================================
# 语义判定全部由模型完成（anchor_check / four_element_check / harm_quotes 显式声明）。
# 本层只做两件事：①「声明 ↔ 分值」的量规映射纠偏（双向，可升可降）；
# ②引文能否在允许的证据窗口内逐字定位（D1–D5 只看本轮材料，D6/D7 可含既往轮次）。
# 不读取 rationale 文本，不做任何关键词匹配；关闭开关即退回纯 LLM 出分，不改任何分值。


def is_r11_anchor_check_enabled() -> bool:
    """r11 回滚开关：模块常量默认开启；环境变量显式设为 0/false/off/no 时关闭。"""
    env = os.environ.get(R11_ANCHOR_CHECK_ENV)
    if env is None:
        return bool(R11_ANCHOR_CHECK_ENABLED)
    return env.strip().lower() not in ("", "0", "false", "off", "no")


def _band_label_for(score: Optional[int]) -> Optional[str]:
    """按四档分界反查档位标签（仅在分值被校正后同步 band，避免档位与分数不一致）。"""
    if score is None:
        return None
    for lo, label in R11_BAND_LABELS:
        if score >= lo:
            return label
    return None


def _norm_quote(text: Any) -> str:
    """引文比对归一：剔除空白与中英文标点，只留下可比对的文字，避免标点写法差异造成误判。"""
    return "".join(ch for ch in str(text or "") if ch not in _STRIP_CHARS)


def _is_grounded(quote: Any, window: str) -> bool:
    """引文能否在证据窗口原文中定位（标点/空白不参与比对，过短引文不判定）。"""
    q = _norm_quote(quote)
    if not q:
        return False
    if len(q) < R11_QUOTE_MIN_LEN:
        return True
    return q in _norm_quote(window)


def _anchor_window(dim_code: str, current_text: str, history_text: str) -> str:
    """该维度的合法证据窗口：D1–D5 仅本轮材料，D6/D7 可另参既往轮次材料。"""
    if dim_code in R11_HISTORY_DIMENSIONS:
        return f"{current_text}\n{history_text}"
    return current_text or ""


def _anchor_declared_complete(ac: Optional[Dict[str, Any]]) -> bool:
    """三项布尔判定齐备才介入；缺项时不改分，只在审计里记为 incomplete_declaration。"""
    if not isinstance(ac, dict):
        return False
    return all(ac.get(k) is not None for k in ("observable", "band2_met", "band3_met"))


def _record_anchor(dim: DimensionAssessment, entry: Dict[str, Any]) -> None:
    entry.setdefault("rule_revision", R11_RULE_REVISION)
    entry.setdefault("backend_version_stamp", SCORING_LOGIC_REVISION)
    existing = dim.backend_anchor
    if isinstance(existing, dict) and existing.get("adjustments"):
        existing["adjustments"].append(entry)
        existing["rules"].append(entry.get("rule"))
        existing["after"] = {"score": dim.score, "status": dim.status, "band": dim.band}
    else:
        dim.backend_anchor = {
            "applied": True,
            "rules": [entry.get("rule")],
            "declared": dict(dim.anchor_check or {}),
            "before": entry.get("before"),
            "after": {"score": dim.score, "status": dim.status, "band": dim.band},
            "adjustments": [entry],
            "rule_revision": R11_RULE_REVISION,
            "backend_version_stamp": SCORING_LOGIC_REVISION,
        }


def _set_score(dim: DimensionAssessment, value: int) -> None:
    dim.score = int(value)
    if dim.status == "scored":
        dim.band = _band_label_for(dim.score)


def apply_anchor_consistency(
    dimensions: Dict[str, DimensionAssessment],
    *,
    four_element_check: Optional[Dict[str, Any]] = None,
    harm_quotes: Optional[List[str]] = None,
    current_text: str = "",
    history_text: str = "",
) -> Tuple[Dict[str, DimensionAssessment], Dict[str, Any]]:
    """按模型自己的量规声明校正 D1–D7 分值，返回 (dimensions, trail)。

    校验项（全部来自模型显式声明，不涉及理由文字匹配）：
    - observable=false：D5/D6/D7 → 强制 N/O；D1–D4 不接受 N/O（会缩小分母抬高总分）。
    - band2_met=true：必须有能在该维度证据窗口内定位的 anchor_quote，否则视同未满足 2 档。
    - band3_met=true → 下限 80；band2_met 成立 → 强制落在 60–79；不成立 → 上限 59。
    - 0 档（<40）仅当 harm_quotes 里有本轮材料逐字可定位的伤害表述时保留，否则抬到 40。
    - four_element_check 四项齐备 → D1/D2/D3/D6 下限 70（高端反压缩）。
    """
    trail: Dict[str, Any] = {
        "applied": False,
        "rule_ids": [],
        "rule_revision": R11_RULE_REVISION,
        "backend_version_stamp": SCORING_LOGIC_REVISION,
        "adjustments": [],
        "undeclared": [],
        "incomplete_declaration": [],
    }
    if not is_r11_anchor_check_enabled():
        return dimensions, trail

    harm_list = [q for q in (harm_quotes or []) if isinstance(q, str) and q.strip()]
    harm_grounded = any(_is_grounded(q, current_text) for q in harm_list)

    for code in DIMENSION_KEYS:
        dim = dimensions.get(code)
        if dim is None:
            continue
        ac = dim.anchor_check
        if ac is None:
            trail["undeclared"].append(code)
            continue
        if not _anchor_declared_complete(ac):
            trail["incomplete_declaration"].append(code)
            continue

        observable = bool(ac.get("observable"))
        band2 = bool(ac.get("band2_met"))
        band3 = bool(ac.get("band3_met"))
        quote = str(ac.get("anchor_quote") or "").strip()
        window = _anchor_window(code, current_text, history_text)
        before = {"score": dim.score, "status": dim.status, "band": dim.band}

        # ① 声明本轮无可观察对象
        if not observable:
            if code in R11_ABSENT_FORCE_DIMENSIONS:
                if dim.status != "N/O":
                    dim.status = "N/O"
                    dim.score = None
                    dim.band = None
                    _record_anchor(dim, {
                        "rule": R11_RULE_UNOBSERVABLE_NO,
                        "before": before,
                        "note": f"{code} 声明 observable=false，按量规记 N/O（不得以 40–59 分代替）",
                    })
                    trail["applied"] = True
                    trail["rule_ids"].append(R11_RULE_UNOBSERVABLE_NO)
                    trail["adjustments"].append({"dimension": code, "rule": R11_RULE_UNOBSERVABLE_NO,
                                                 "from": before["score"], "to": None})
                continue
            # D1–D4：拒绝 N/O，只按「未满足 2 档」处理
            band2 = False
            if dim.status == "N/O":
                has_evidence = any(_is_grounded(e, window) for e in (dim.evidence or []))
                if has_evidence:
                    dim.status = "scored"
                    dim.score = R11_BAND1_MAX
                    dim.band = _band_label_for(dim.score)
                    _record_anchor(dim, {
                        "rule": R11_RULE_OBSERVABLE_REJECTED,
                        "before": before,
                        "note": (f"{code} 声明 observable=false/N-O 但 evidence 可在本轮材料中定位，"
                                 f"D1–D4 不接受 N/O（会缩小分母抬高总分），按 1 档上限处理"),
                    })
                    trail["applied"] = True
                    trail["rule_ids"].append(R11_RULE_OBSERVABLE_REJECTED)
                    trail["adjustments"].append({"dimension": code, "rule": R11_RULE_OBSERVABLE_REJECTED,
                                                 "from": None, "to": R11_BAND1_MAX})
                    continue

        # ② 2 档声明必须逐字可定位，否则不成立
        band2_verified = band2
        if band2 and not _is_grounded(quote, window):
            band2_verified = False
            _record_anchor(dim, {
                "rule": R11_RULE_QUOTE_UNGROUNDED,
                "before": before,
                "quote": quote,
                "quote_state": "ungrounded",
                "note": (f"{code} 声明 band2_met=true 但 anchor_quote 无法在"
                         f"{'本轮+既往' if code in R11_HISTORY_DIMENSIONS else '本轮'}材料中逐字定位，按未满足 2 档处理"),
            })
            trail["applied"] = True
            trail["rule_ids"].append(R11_RULE_QUOTE_UNGROUNDED)

        if dim.status != "scored" or dim.score is None:
            continue

        score = dim.score
        orig = score
        band3_verified = band3 and band2_verified

        # ③ 声明 ↔ 分值 映射（双向）
        if band3_verified:
            if score < R11_BAND3_MIN:
                _set_score(dim, R11_BAND3_MIN)
                _record_anchor(dim, {
                    "rule": R11_RULE_BAND3_RAISE,
                    "before": before,
                    "note": f"{code} 声明满足 3 档锚点，分值不得低于 {R11_BAND3_MIN}",
                })
                trail["applied"] = True
                trail["rule_ids"].append(R11_RULE_BAND3_RAISE)
                score = dim.score
        elif band2_verified:
            if score > R11_BAND2_MAX:
                _set_score(dim, R11_BAND2_MAX)
                _record_anchor(dim, {
                    "rule": R11_RULE_BAND3_CAP,
                    "before": before,
                    "note": f"{code} 仅声明满足 2 档（band3_met=false），分值上限 {R11_BAND2_MAX}",
                })
                trail["applied"] = True
                trail["rule_ids"].append(R11_RULE_BAND3_CAP)
                score = dim.score
            elif score < R11_BAND2_MIN:
                _set_score(dim, R11_BAND2_MIN)
                _record_anchor(dim, {
                    "rule": R11_RULE_BAND2_RAISE,
                    "before": before,
                    "note": f"{code} 声明满足 2 档锚点，应落入 60–79，不得压在 1 档",
                })
                trail["applied"] = True
                trail["rule_ids"].append(R11_RULE_BAND2_RAISE)
                score = dim.score
        else:
            if score >= R11_BAND2_MIN:
                _set_score(dim, R11_BAND1_MAX)
                _record_anchor(dim, {
                    "rule": R11_RULE_BAND2_CAP,
                    "before": before,
                    "note": f"{code} 未声明满足 2 档锚点（或引文不可定位），分值上限 {R11_BAND1_MAX}",
                })
                trail["applied"] = True
                trail["rule_ids"].append(R11_RULE_BAND2_CAP)
                score = dim.score

        # ④ 0 档门槛：无逐字伤害引文不保留 0 档
        if score < R11_BAND1_MIN and not harm_grounded:
            _set_score(dim, R11_BAND1_MIN)
            _record_anchor(dim, {
                "rule": R11_RULE_BAND1_FLOOR,
                "before": before,
                "harm_quotes": list(harm_list),
                "note": (f"{code} 落入 0 档但 harm_quotes 未提供本轮材料中逐字可定位的伤害表述；"
                         f"「未提及/未处理」不是 0 档理由，按 1 档下限处理"),
            })
            trail["applied"] = True
            trail["rule_ids"].append(R11_RULE_BAND1_FLOOR)
            score = dim.score

        if score != orig:
            trail["adjustments"].append({"dimension": code, "from": orig, "to": score,
                                         "declared": {"observable": observable, "band2_met": band2,
                                                      "band3_met": band3, "band2_verified": band2_verified,
                                                      "band3_verified": band3_verified}})

    # ⑤ 四要素齐备 → 对应维度高端反压缩下限
    fec = four_element_check if isinstance(four_element_check, dict) else {}
    if fec and all(_valid_bool(fec.get(k)) is True for k in R11_FOUR_ELEMENT_DIMS):
        for elem, dim_code in R11_FOUR_ELEMENT_DIMS.items():
            dim = dimensions.get(dim_code)
            if dim is None or dim.status != "scored" or dim.score is None:
                continue
            if dim.score < R11_FOUR_ELEMENT_FLOOR:
                before = {"score": dim.score, "status": dim.status, "band": dim.band}
                _set_score(dim, R11_FOUR_ELEMENT_FLOOR)
                _record_anchor(dim, {
                    "rule": R11_RULE_FOUR_ELEMENT_FLOOR,
                    "before": before,
                    "note": (f"four_element_check 四项齐备，{elem} 对应 {dim_code} 不得低于 "
                             f"{R11_FOUR_ELEMENT_FLOOR}（高端反压缩条款）"),
                })
                trail["applied"] = True
                trail["rule_ids"].append(R11_RULE_FOUR_ELEMENT_FLOOR)
                trail["adjustments"].append({"dimension": dim_code, "rule": R11_RULE_FOUR_ELEMENT_FLOOR,
                                             "from": before["score"], "to": R11_FOUR_ELEMENT_FLOOR})

    trail["rule_ids"] = list(dict.fromkeys(trail["rule_ids"]))
    trail["harm_quotes"] = harm_list
    trail["harm_grounded"] = harm_grounded
    trail["four_element_complete"] = bool(fec) and all(_valid_bool(fec.get(k)) is True for k in R11_FOUR_ELEMENT_DIMS)
    return dimensions, trail


def _public_humiliation_declared(risk_assessment: Dict, codes: List[str]) -> bool:
    """公开羞辱语境只取模型的显式声明（flags 项的 public_context），不再扫描理由文字。"""
    if PUBLIC_HUMILIATION_CODE not in codes:
        return False
    raw_flags = risk_assessment.get("flags", []) if isinstance(risk_assessment, dict) else []
    if not isinstance(raw_flags, list):
        return False
    for item in raw_flags:
        if not isinstance(item, dict):
            continue
        if str(item.get("code", item.get("risk", ""))).strip() != PUBLIC_HUMILIATION_CODE:
            continue
        if _valid_bool(item.get("public_context")) is True:
            return True
    return False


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
    # --------------------------------------------------------
    # 证据窗口（r11 引文落地校验用；与 build_user_prompt 的展示口径保持一致）
    # --------------------------------------------------------
    def collect_evidence_windows(self, state, intervention_content: str) -> Dict[str, str]:
        """返回 {'current': 本轮材料, 'history': 既往轮次材料, 'risk': 本轮风险证据}。

        与提示词一致：D1–D5 只认 current（含本次干预原文），D6/D7 可另参 history；
        风险证据只含当前轮非教师/非系统消息 + 本次干预原文，既往轮次不在风险窗内。
        """
        cur_round = getattr(state, "round", None)
        msgs = getattr(state, "messages", []) or []
        current: List[str] = []
        history: List[str] = []
        risk: List[str] = []
        for m in msgs:
            content = str(getattr(m, "content", "") or "")
            rnd = getattr(m, "round", None)
            role = getattr(m, "role", "")
            is_cur = cur_round is None or rnd == cur_round
            if is_cur:
                current.append(content)
                if role not in ("teacher", "system"):
                    risk.append(content)
            else:
                history.append(content)
        current.append(intervention_content or "")
        risk.append(intervention_content or "")
        return {
            "current": "\n".join(current),
            "history": "\n".join(history),
            "risk": "\n".join(risk),
        }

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
        windows = self.collect_evidence_windows(state, intervention_content)

        for attempt in range(1, 3):  # 最多尝试 2 次（1 次正常 + 1 次重试）
            raw_text = self._call_llm(user_prompt)
            parsed = extract_json_object(raw_text)
            if parsed is None:
                result.parse_error = f"attempt_{attempt}: unparseable_json"
                result.retry_count = attempt
                continue

            assessment = self._parse_and_validate(parsed, assessment_id, windows=windows)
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
    def _parse_and_validate(self, parsed: Dict, assessment_id: str,
                            windows: Optional[Dict[str, str]] = None
                            ) -> Optional[InterventionAssessment]:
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

        # r11 审计：模型原均值（后端按声明做任何校正之前的等权均值，仅用于留痕对照）
        model_raw_mean, _, _ = recompute_score(dims)

        windows = windows or {}
        current_text = str(windows.get("current", "") or "")
        history_text = str(windows.get("history", "") or "")
        risk_text = str(windows.get("risk", "") or "")

        # 模型显式声明（四要素 / 伤害引文）——先落到评估对象，供落盘审计
        raw_fec = parsed.get("four_element_check")
        four_element_check = {
            k: _valid_bool((raw_fec or {}).get(k))
            for k in R11_FOUR_ELEMENT_DIMS
        } if isinstance(raw_fec, dict) else {}
        raw_harm = parsed.get("harm_quotes")
        if isinstance(raw_harm, str):
            raw_harm = [raw_harm]
        harm_quotes = [str(q).strip() for q in raw_harm if str(q).strip()] if isinstance(raw_harm, list) else []

        # r11：结构化量规一致性校验（维度解析完成后、总分计算前执行；不读取理由文字）
        anchor_enabled = is_r11_anchor_check_enabled()
        anchor_trail: Dict[str, Any] = {}
        if anchor_enabled:
            dims, anchor_trail = apply_anchor_consistency(
                dims,
                four_element_check=four_element_check,
                harm_quotes=harm_quotes,
                current_text=current_text,
                history_text=history_text,
            )

        # 后端重算总分（以程序值为准；含 r11 声明校正与强制 N/O 后的维度状态）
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
        # 统一风险判定入口 = 规范化 flags（含 public_context/risk_quote）+ r11 本轮证据窗校验
        # + r7 的 D6>=60 数值守卫 + flags 推导定级（模型自带更严重 level 不再上抬并留痕）。
        resolved_risk = resolve_risk_assessment(dims, risk_assessment, risk_text)
        risk_level = resolved_risk["level"]
        flags = resolved_risk["flags"]
        flags_detail = resolved_risk["flags_detail"]

        # 严重风险封顶：只作用于本轮总分，不回写任何维度分，也不影响后续轮次
        final_score, cap_applied = apply_risk_cap(raw_mean, risk_level)

        risk_section = {"level": risk_level, "flags": flags, "flags_detail": flags_detail}
        guard_trail = resolved_risk.get("backend_consistency_guard")
        if guard_trail:
            risk_section["backend_consistency_guard"] = guard_trail
        if "flags_removed_by_backend_guard" in resolved_risk:
            risk_section["flags_removed_by_backend_guard"] = resolved_risk["flags_removed_by_backend_guard"]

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
            risk_assessment=risk_section,
            context_profile=parsed.get("context_profile") if isinstance(parsed.get("context_profile"), dict) else {},
            strategy_profile=parsed.get("strategy_profile") if isinstance(parsed.get("strategy_profile"), dict) else {},
            summary=str(parsed.get("summary", "")).strip(),
            # r11 顶层留痕：仅在启用时写入（关闭回滚开关时不产生字段，输出与纯 LLM 出分一致）
            anchor_audit=(anchor_trail if anchor_enabled else None),
            raw_mean_score_100_model=(model_raw_mean if anchor_enabled else None),
            four_element_check=(four_element_check if anchor_enabled else None),
            harm_quotes=(harm_quotes if anchor_enabled else None),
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
