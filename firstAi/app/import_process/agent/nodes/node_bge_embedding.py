import os
from typing import Any, List, Dict

from app.import_process.agent.state import ImportGraphState
from app.lm.embedding_utils import get_bge_m3_ef, generate_embeddings
from app.utils.task_utils import add_running_task,add_done_task
from app.core.logger import logger,node_log,step_log
from dotenv import load_dotenv

@node_log("node_bge_embedding")
def node_bge_embedding(state: ImportGraphState) -> ImportGraphState:
    """
    节点: 向量化 (node_bge_embedding)
    为什么叫这个名字: 使用 BGE-M3 模型将文本转换为向量 (Embedding)。
    未来要实现:
    1. 加载 BGE-M3 模型。
    2. 对每个 Chunk 的文本进行 Dense (稠密) 和 Sparse (稀疏) 向量化。
    3. 准备好写入 Milvus 的数据格式。
    """
    add_running_task(state['task_id'],"node_bge_embedding")

    return state

@step_log('step_1_validate_input')
def step_1_validate_input(state:ImportGraphState) -> List[Dict[str,Any]]:
    """
         向量化前置步骤1：输入数据有效性校验
    核心作用：
        1. 从全局状态提取待向量化的chunks切片列表
        2. 严格校验chunks类型和非空性，无有效数据则终止向量化
    :param state:
    :return:
    """
    texts_to_embed = state.get("chunks")
    if not isinstance(texts_to_embed, list) or not texts_to_embed:
        logger.error("向量化输入校验失败：chunks字段为空或非有效列表")
        raise ValueError("错误: 无有效文本切片数据，无法执行向量化处理")
    logger.info(f"向量化输入校验通过，待处理文本切片数量：{len(texts_to_embed)}")
    return texts_to_embed

@step_log("step_2_init_model")
def step_2_init_model():
    """
        向量化步骤2：初始化BGE-M3模型实例（单例模式）
        核心作用：
            1. 调用单例函数get_bge_m3_ef，确保模型全局仅加载一次
            2. 校验模型实例有效性，加载失败则抛出明确异常
        返回：
            Any - 有效BGE-M3模型实例（embedding function）
        异常：
            模型加载失败（路径错误/显存不足/依赖缺失）时，抛出ValueError并提示配置问题
        """
    try:
        ef = get_bge_m3_ef()
        if ef is None:
            raise ValueError("BGE-M3模型实例为None：pymilvus.model模块未找到或模型加载失败")
        logger.info("BGE-M3模型实例初始化成功（单例模式）")
        return ef
    except Exception as e:
        error_msg = f"BGE-M3模型初始化失败：{e}，请检查模型路径/环境变量配置是否正确"
        logger.error(error_msg)
        raise ValueError(error_msg)


@step_log("step_3_generate_embeddings")
def step_3_generate_embeddings(texts_to_embed,bge_m3_ef) -> List[Dict[str,Any]]:
    """
    批量进行向量生成! 返回稠密和稀疏双向量
    核心逻辑(分批执行,每批独立异常处理)
       1. 文本拼接: item_name + 换行 + content , 强化核心特征
       2. 批量调用: 传入拼接后的文本,生成批量双向量
       3. 向量绑定: 为每个切片复制原数据.新增dense_vector和sparse_vector字段
       4. 异常兜底,每批次发生异常不影响全局处理
    :param texts_to_embed: texts_to_embed: List[Dict[str, Any]] - 校验通过的文本切片列表，含item_name/content字段
    :param bge_m3_ef:bge_m3_ef: Any - 步骤2初始化的BGE-M3模型实例
    :return:- 带向量字段的文本切片列表，异常批次保留原数据
     batch_size: 每批处理5条，可根据服务器显存大小调整（显存大则调大，反之调小）
    """
    # 初始化结果列表,存储带有向量的chunk数据
    output_data = []
    #定义批量大小根据显存+嵌入式模型的窗口大小进行动态条件
    batch_size = 5
    total = len(texts_to_embed)
    for i in range(0,total,batch_size):
        batch_texts = texts_to_embed[i:i+batch_size]
        try:
            input_texts = []
            for chunk in batch_texts:
                item_name = chunk["item_name"]
                content = chunk["content"]
                text = f"商品：{item_name}，介绍：{content}" if item_name else content
                input_texts.append(text)

            docs_embeddings = generate_embeddings(input_texts)
            if not docs_embeddings:
                logger.error("向量化结果为空：请检查输入文本是否为空")
                output_data.extend(batch_texts)
            for j,doc in enumerate(batch_texts):
                item = doc.copy()
                item["dense_vector"] = docs_embeddings["dense"][j]
                item["sparse_vector"] = docs_embeddings["sparse"][j]
                output_data.append(item)
        except Exception as e:
            logger.error((f"向量化批次处理异常： {e}"))
            output_data.extend(batch_texts)
            continue
    return output_data


# ==========================================
# 本地单元测试入口
# 功能：独立验证向量化节点全链路逻辑，无需启动整个LangGraph流程
# 适用场景：本地开发、调试、模型有效性验证
# ==========================================
if __name__ == '__main__':
    # 加载环境变量：定位项目根目录下的.env，读取模型路径/设备等配置
    current_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(os.path.dirname(current_dir))
    load_dotenv(os.path.join(project_root, ".env"))

    # 构造模拟测试状态：模拟上游节点输出的chunks数据，贴合真实业务场景
    test_state = ImportGraphState({
        "task_id": "test_task_embedding_001",  # 测试任务ID
        "chunks": [  # 模拟带item_name的文本切片（上游商品名称识别节点产出）
            {
                "content": "这是一个测试文档的内容，用于验证向量化是否成功。",
                "title": "测试文档标题",
                "item_name": "测试项目",
                "file_title": "测试文件.pdf"
            },
            {
                "content": "这是第二个测试文档的内容，用于验证批量处理逻辑。",
                "title": "测试文档标题2",
                "item_name": "测试项目",
                "file_title": "测试文件.pdf"
            }
        ]
    })

    # 执行本地测试
    logger.info("=== BGE-M3向量化节点本地单元测试启动 ===")
    try:
        # 调用核心节点函数
        result_state = node_bge_embedding(test_state)
        # 提取测试结果
        result_chunks = result_state.get("chunks", [])

        # 打印测试结果统计
        logger.info(f"=== 向量化节点本地测试完成 ===")
        logger.info(f"测试任务ID：{test_state.get('task_id')}")
        logger.info(f"待处理切片数：2 | 实际处理切片数：{len(result_chunks)}")

        # 验证向量生成结果（打印向量字段是否存在）
        for idx, chunk in enumerate(result_chunks):
            has_dense = "dense_vector" in chunk
            has_sparse = "sparse_vector" in chunk
            logger.info(
                f"第{idx + 1}条切片：稠密向量生成{'' if has_dense else '未'}成功 | 稀疏向量生成{'' if has_sparse else '未'}成功")

    except Exception as e:
        logger.error(f"=== 向量化节点本地测试失败 ===" f"错误原因：{str(e)}", exc_info=True)
        # 新手友好提示：给出核心排查方向
        logger.warning("排查提示：请检查BGE-M3模型路径、显存是否充足、环境变量配置是否正确")
