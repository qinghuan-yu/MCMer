"""
Agent-to-Agent 通信数据模型
"""
from pydantic import BaseModel, Field


class Citation(BaseModel):
    """文献引用"""
    title: str
    authors: str = ""
    year: str = ""
    doi: str = ""
    url: str = ""


class CoderToWriter(BaseModel):
    """代码手 -> 写作手"""
    coder_response: str | None = None       # LLM 最后的文字输出（含对结果的文字描述）
    created_images: list[str] = Field(default_factory=list)           # 本次执行新生成的图片文件名列表
    structured_result_files: list[str] = Field(default_factory=list)  # 本次执行生成/更新的结构化结果文件


class WriterResponse(BaseModel):
    """写作手响应"""
    response_content: str                    # 论文正文（Markdown）
    footnotes: list = Field(default_factory=list)                     # 文献引用脚注
