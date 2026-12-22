"""Prompt 模板管理。"""
from __future__ import annotations

import tomli
from pathlib import Path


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
