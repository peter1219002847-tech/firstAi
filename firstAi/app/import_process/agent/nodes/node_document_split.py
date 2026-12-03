import json
import os
import re
from pathlib import Path
from typing import Tuple, List, Dict

from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.core.logger import logger, node_log, step_log
from app.import_process.agent.state import ImportGraphState
from app.utils.task_utils import add_running_task, add_done_task

# ====================== 全局配置（可根据模型调整）======================
# 单个文本块最大长度（控制不超过模型上下文）
CHUNK_SIZE = 200 # 小值方便测试切割
# 块之间重叠长度（保证语义不丢失）
CHUNK_OVERLAP = 20

@node_log("node_document_split")
def node_document_split(state: ImportGraphState) -> ImportGraphState:
    """
    节点: 文档切分 (node_document_split)
    为什么叫这个名字: 将长文档切分成小的 Chunks (切片) 以便检索。
    未来要实现:
    1. 基于 Markdown 标题层级进行递归切分。
    2. 对过长的段落进行二次切分。
    3. 生成包含 Metadata (标题路径) 的 Chunk 列表。
    """
    return state

def step_1_get_content(state) -> Tuple[str, str]:
    """
      数据清晰,处理md_content中不同系统的换成分割! 统一处理
      并且获取文件file_tile用于整个内容title兜底
      :param state:
      :return:
      """
    # 1. 获取md_content内容
    md_content = state['md_content']
    if not md_content:
        logger.error(f"没有输入内容")
        raise RuntimeError("没有输入内容")
    md_content = md_content.replace('\r\n', '\n').replace('\r', '\n')
    file_title = state.get('file_title','default_file')
    return file_title, md_content

@step_log("step_2_split_by_title")
def step_2_split_by_title(md_content, file_title) -> List[Dict]:
    title_pattern = re.compile(r'^\s*#{1,6}\s+.+')
    lines = md_content.split('\n')
    #准备存储数据容器
    chunks = []
    current_title = ""
    current_lines = []
    in_code_block = False
    title_count = 0
    for line in lines:
        strip_line = line.strip()
        #判断是否在代码块中
        if strip_line.startswith("```") or strip_line.startswith("~~~"):
            in_code_block = not in_code_block
            current_lines.append(line)
            continue
        if not in_code_block and title_pattern.match(strip_line):
            if current_title:
                chunks.append({
                    "title": current_title,
                    "content": "\n".join(current_lines),
                    "file_title": file_title
                })
            #重置变量（记录当前行）
            current_title = strip_line
            current_lines = [strip_line]
            title_count += 1
        else:
            #添加行内容还是标题内容非代码行
            current_lines.append((strip_line))
    #最后一块存储（最后一次跳出循环没有保存
    if current_title:
        chunks.append({
            "title": current_title.strip(),
            "content": "\n".join(current_lines),
            "file_title": file_title
        })
    if not chunks:
        chunks = [{
            "title": "无主题",
            "content": md_content,
            "file_title": file_title
        }]
    return chunks,title_count,len(lines)

@step_log("step_3_refine_chunks")
def step_3_refine_chunks(sections) -> List[Dict]:
    """
    同一标题下，同一语义，进行二次超长切割
    :param sections: 按标题切割数据
    :return: 二次切割数据
    """
    spliter = RecursiveCharacterTextSplitter(
        chunk_size=CHUNK_SIZE,
        chunk_overlap=CHUNK_OVERLAP,
        #切割优先级：段落、换行、句子、空格
        separators=["\n\n","\n","。","；","!"," "]
    )
    #进行切割
    final_chunks = []
    for section in sections:
        #进行二次切割
        sub_chunks = spliter.split_text(section["content"])
        has_multiple_chunks = len(sub_chunks) > 1
        #生成带编号的子块
        for idx,chunk in enumerate(sub_chunks,start=1):
            current_title = f"{section['title']}_{idx}" if has_multiple_chunks else f"{section['title']}"
            final_chunks.append({
                "title": current_title,
                "content": chunk.strip(),
                "file_title": section["file_title"],
                "parent_title": section["title"],
                "part": idx
            })
    return final_chunks

def step_4_backup_chunks(final_chunks , state):
    """
    进行最终数据备份
    :param final_chunks: 要备份的数据
    :param state:获取Local——dir文件夹
    :return:
    """
    backup_file_path = Path(state['md_path']).parent / "backup_chunks.json"

    with open(backup_file_path, "w", encoding='utf-8') as f:
        json.dump(
            final_chunks,
            f,
            ensure_ascii=False,#中文直接原文存储
            indent=4,
        )


if __name__ == '__main__':
    """
    单元测试：联合node_md_img（图片处理节点）进行集成测试
    测试条件：1.已配置.env（MinIO/大模型环境） 2.存在测试MD文件 3.能导入node_md_img
    测试流程：先运行图片处理→再运行文档切分，验证端到端流程
    """

    """本地测试入口：单独运行该文件时，执行MD图片处理全流程测试"""
    from app.utils.path_util import PROJECT_ROOT
    from app.import_process.agent.nodes.node_md_img import node_md_img

    logger.info(f"本地测试 - 项目根目录：{PROJECT_ROOT}")

    # 测试MD文件路径（需手动将测试文件放入对应目录）
    test_md_name = os.path.join(r"output\Panda Pro系列打印机用户手册V1.04-20251029", "Panda Pro系列打印机用户手册V1.04-20251029.md")
    test_md_path = os.path.join(PROJECT_ROOT, test_md_name)

    # 校验测试文件是否存在
    if not os.path.exists(test_md_path):
        logger.error(f"本地测试 - 测试文件不存在：{test_md_path}")
        logger.info("请检查文件路径，或手动将测试MD文件放入项目根目录的output目录下")
    else:
        # 构造测试状态对象，模拟流程入参
        test_state = {
            "md_path": test_md_path,
            "task_id": "test_task_123456",
            "md_content": "",
            "file_title": "Panda Pro系列打印机用户手册V1.04-20251029",
            "local_dir":os.path.join(PROJECT_ROOT, "output"),
        }
        logger.info("开始本地测试 - MD图片处理全流程")
        # 执行核心处理流程
        result_state = node_md_img(test_state)
        logger.info(f"本地测试完成 - 处理结果状态：{result_state}")
        logger.info("\n=== 开始执行文档切分节点集成测试 ===")

        logger.info(">> 开始运行当前节点：node_document_split（文档切分）")
        final_state = node_document_split(result_state)
        final_chunks = final_state.get("chunks", [])
        logger.info(f"✅ 测试成功：最终生成{len(final_chunks)}个有效Chunk{final_chunks}")