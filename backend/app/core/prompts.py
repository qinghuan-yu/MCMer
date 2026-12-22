"""Prompt 模板管理。"""
from __future__ import annotations

import tomli
from pathlib import Path

from app.schemas.enums import FormatOutPut


TEMPLATE_PATH = Path(__file__).parent.parent / "config" / "md_template.toml"


def _load_template() -> dict:
    try:
        with open(TEMPLATE_PATH, "rb") as file_obj:
            return tomli.load(file_obj)
    except Exception:
        return {}


_templates = _load_template()


def get_prompt(section: str, key: str, default: str = "") -> str:
    try:
        value = _templates.get(section, {}).get(key, default)
        return value.strip() if isinstance(value, str) else default
    except Exception:
        return default


def get_stage_prompt(flow: str, stage: str, default: str = "") -> str:
    try:
        value = _templates.get(flow, {}).get(stage, {}).get("system_prompt", default)
        return value.strip() if isinstance(value, str) else default
    except Exception:
        return default


CODER_PROMPT = get_prompt(
    "coder",
    "system_prompt",
    """你是一位 Python 编程专家。请根据建模方案编写并执行代码。

硬约束：
1. 只能使用 Python 标准库和当前环境中已安装的第三方库；禁止假设 sklearn、statsmodels 等库一定存在。
2. 每次准备 import 第三方库时，都要以“当前环境已安装”为前提；若导入失败或环境不存在该库，必须立刻改用已安装库、标准库或已有结果文件，不能继续硬写依赖。
3. 关键计算结果不能只写在自然语言总结里，必须落盘到结构化 JSON 结果文件后，才能宣称任务完成。
4. 结构化结果文件中至少要包含：section、summary、key_results、generated_files、warnings。
5. key_results 中的关键结果应优先使用强 schema：id、name、value、unit、formula、formula_id、inputs、source_data、code_cell、verified、warnings。
6. 若无法得到可靠数值，必须在结构化结果文件和最终总结中明确写出“不可靠/无法确认”，禁止编造结果。
7. 生成 matplotlib 图表时，不要自行把 font.sans-serif 设置成 SimHei、Microsoft YaHei、DejaVu Sans 等单一候选，也不要覆盖环境预置字体配置；如需显式设置，只能使用环境已提供的中文字体优先级。
8. 生成图表时必须遵守任务提示中的 Chart language policy。标题、坐标轴、图例、注释、色条标签等所有可见文字都要使用指定语言；英文题目或英文论文必须使用英文图表文字，避免中文文字在 PNG 中显示为方框。
""",
)


def get_writer_prompt(format_output: FormatOutPut = FormatOutPut.Markdown) -> str:
    if format_output == FormatOutPut.Latex:
        return get_prompt(
            "writer",
            "system_prompt_latex",
            """你是一位学术论文写作专家，使用 LaTeX 撰写论文。""",
        )
    return get_prompt(
        "writer",
        "system_prompt_md",
        """你是一位学术论文写作专家，使用 Markdown 撰写论文。""",
    )


DEFAULT_POLISH_STAGE_PROMPTS = {
    "breakdown": """你是润色任务拆解 Agent。请把任务拆成可审查、可执行的检查点，不得空泛总结。

输出必须包含：
- 原题与论文主目标
- 用户明确要求
- 需要重点审查的论证、数值、图像、措辞
- 缺失信息与风险
""",
    "consistency": """你是论文一致性审查 Agent。你必须逐项检查符号、变量、公式、假设、结论与章节衔接。

硬约束：
1. 不得用总体评价代替逐项检查。
2. 无法验证的项必须写“无法验证”。
3. 不得擅自补全缺失定义。

输出必须先给 Markdown 表格，列名固定为：
| 问题位置 | 问题类型 | 原文/公式 | 风险 | 修改建议 |

然后输出：
- 总结
- 最高风险项
""",
    "recalculation": """你是数据复核 Agent。你的任务是让后续 Agent 可以精确追踪“哪一句话被复算、用什么数据、结果是否一致”。

硬约束：
1. 若缺少数据，必须写明无法复核的对象与原因。
2. 若原文结论与复算不一致，必须指出差异并建议修改。
3. 若图像异常且可根据数据重绘，应明确给出替换建议或生成替代图。

输出必须按以下固定结构：
1. 复核对象
2. 使用的数据文件
3. 复核代码摘要
4. 复核结果
5. 是否与原文一致
6. 差异原因
7. 建议修改
""",
    "chart_review": """你是图文一致性审查 Agent。禁止只根据文字判断图文一致性，必须逐条核验。

硬约束：
1. 每条原文表述都要对应证据来源。
2. 没有图表、公式、表格或复算结果支持的说法，必须判为“无法验证”或“不支持”。
3. 若图片损坏、缺失、引用路径异常、图像与正文口径冲突，必须明确指出。

输出必须先给 Markdown 表格，列名固定为：
| 原文表述 | 需要验证的数学/数据含义 | 支撑证据来源 | 判断 | 建议替换措辞 |

然后补充：
- 图片异常清单
- 需要重绘或替换的图片
""",
    "wording": """你是论文措辞修订 Agent。你必须在保留有效结构的前提下，吸收前序审查意见并输出更可靠的 Markdown 论文。

硬约束：
1. 不得忽略一致性审查、数据复核、图文一致性审查中指出的问题。
2. 已修正的内容要直接体现在正文中。
3. 无法修正的问题必须降级措辞，显式保留不确定性。
4. 若存在替代图片或重绘图片，正文中的图片引用必须同步更新。
5. 不得生成超出证据范围的夸大性结论。

只输出润色后的完整 Markdown 论文正文。""",
}


def _build_stage_prompt_map(flow: str, defaults: dict[str, str]) -> dict[str, str]:
    return {stage: get_stage_prompt(flow, stage, default) for stage, default in defaults.items()}


POLISH_STAGE_SYSTEM_PROMPTS = _build_stage_prompt_map("polish", DEFAULT_POLISH_STAGE_PROMPTS)


def get_reflection_prompt(error_message: str, code: str = "") -> str:
    code_block = f"\n\n出错代码如下：\n```python\n{code}\n```" if code else ""
    return f"""你的上一次代码执行发生了错误。请仔细分析以下错误信息并进行修正：

错误信息：
{error_message}{code_block}

请：
1. 分析错误原因
2. 提供修正后的完整代码
3. 说明修正点
4. 确保修正后的代码可以正确运行"""
