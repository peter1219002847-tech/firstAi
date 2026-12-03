
import os
import shutil
import sys
import time
import zipfile
from pathlib import Path

import requests

from app.core.logger import logger, node_log, step_log
from app.import_process.agent.state import ImportGraphState, create_default_state
from app.utils.task_utils import add_running_task, add_done_task
from app.conf.mineru_config import mineru_config




@node_log("node_pdf_to_md")
def node_pdf_to_md(state: ImportGraphState) -> ImportGraphState:
    """
    节点: PDF转Markdown (node_pdf_to_md)
    为什么叫这个名字: 核心任务是将 PDF 非结构化数据转换为 Markdown 结构化数据。
    """
    # 1.注解日志和进行和完成任务状态处理
    add_running_task(state['task_id'], 'node_pdf_to_md')
    # 2. step_1_validate_paths 校验路径完整以及是否真实存在
    pdf_path_obj , output_dir_pbj = step_1_validate_paths(state)
    # 3. step_2_upload_and_poll
    zip_url = step_2_upload_and_poll(pdf_path_obj, output_dir_pbj)
    # 4. step_3_download_and_extract
    md_path = step_3_download_and_extract(zip_url, output_dir_pbj, pdf_path_obj.stem)
    # 5. 处理响应结果 state进行赋值处理
    state['md_path'] = md_path
    # Path方案 使用read_text()
    # 原始方案
    with open(md_path, 'r', encoding='utf-8') as f:
        state['md_content'] = f.read()
    add_done_task(state['task_id'], 'node_pdf_to_md')
    return state



@step_log("step_1_validate_paths")
def step_1_validate_paths(state):
    """
    步骤1：路径校验与初始化
    校验PDF输入文件与输出目录的有效性，遵循「输入严格校验、输出自动修复」的鲁棒性设计原则：
    1. 校验PDF路径非空且文件真实存在，不存在则直接抛出异常（快速失败）
    2. 校验输出目录，为空则赋予默认值，不存在则自动创建（自动容错）
    3. 统一转换为Path对象处理，保证路径操作的规范性与跨平台兼容性
    :param state: 流程状态字典，包含pdf_path、local_dir
    :return: 无返回值，直接修改状态字典
    """
    pdf_path = state.get("pdf_path","").strip()
    local_dir = state.get("local_dir","").strip()
    if not pdf_path:
        raise ValueError("pdf_path不能为空，请提供有效的PDF文件路径")
    if not local_dir:
        local_dir = PROJECT_ROOT / "output"
        state['local_dir'] = str(local_dir)
        logger.warning(f"未指定输出目录，使用默认路径local_dir:{local_dir}")
    pdf_path_obj = Path(pdf_path)
    local_dir_obj = Path(local_dir)
    if not pdf_path_obj.exists():
        raise FileNotFoundError(f"PDF文件不存在：{pdf_path_obj}，请检查文件路径是否正确")
    if not local_dir_obj.exists():
        logger.warning(f"输出目录不存在，自动创建：{local_dir_obj}")
        local_dir_obj.mkdir(parents=True, exist_ok=True)
    return pdf_path_obj, local_dir_obj

@step_log("step_2_upload_and_poll")
def step_2_upload_and_poll(pdf_path_obj, output_dir_obj):
    """
    步骤2：上传PDF至MinerU并轮询解析任务状态
    核心流程：配置校验 → 获取上传链接 → 文件上传（含重试） → 任务轮询（直至完成/失败/超时）
    参数：pdf_path_obj-已校验的PDF Path对象；output_dir_obj-输出目录Path对象
    返回：解析结果ZIP包下载链接full_zip_url
    异常：ValueError(配置缺失)、RuntimeError(请求/上传失败)、TimeoutError(任务超时)
    """
    # 1. 前期配置校验，拦截无效配置
    if not mineru_config.base_url or not mineru_config.api_key:
        raise ValueError("MinerU服务地址(base_url)或API密钥(api_key)未配置，请检查配置文件！")
    #2、构造请求头，调用批量接口获取预签名上传地址与批次ID
    request_headers = {
        "Authorization": f"Bearer {mineru_config.api_key}",
        "Content-Type": "application/json",
    }
    url_get_upload = f"{mineru_config.base_url}/file-urls/batch"
    req_data = {
        "files": [{"name": pdf_path_obj.name}],
        "model_version":"vlm"
    }
    response = requests.post(url_get_upload, json=req_data, headers=request_headers)
    if response.status_code != 200:
        raise RuntimeError(f"请求MinerU服务失败，状态码：{response.status_code}，响应内容：{response.text}")

    resp_data = response.json()
    if resp_data["code"] != 0:
        raise RuntimeError(f"MinerU接口返回失败，code：{resp_data['code']}，msg：{resp_data['msg']}")

    # 提取预签名上传地址与任务批次ID
    signed_url = resp_data["data"]["file_urls"][0]
    batch_id = resp_data["data"]["batch_id"]
    file_data = pdf_path_obj.read_bytes()
    with requests.Session() as session:
        session.trust_env = False
        put_response = session.put(signed_url,data=file_data,timeout=60)
        if put_response.status_code != 200:
            raise RuntimeError(f"PDF文件上传失败，状态码：{put_response.status_code}，响应：{put_response.text}")
    # 5. 轮询解析任务状态（带超时控制 + 服务端异常自动重试）
    poll_url = f"{mineru_config.base_url}/extract-results/batch/{batch_id}"
    timeout_seconds = 600  # 最大超时时间10分钟
    poll_interval = 3  # 轮询间隔3秒
    start_time = time.time()

    logger.debug("开始轮询MinerU解析结果...")
    while True:
        if time.time() - start_time > timeout_seconds:
            raise TimeoutError(f"MinerU解析任务超时（超时时间{timeout_seconds}秒），请检查服务或文件大小")
        try:
            poll_response = requests.get(poll_url, headers=request_headers, timeout=10)
        except Exception as e:
            logger.warning(f"轮询请求异常，将重试：{str(e)}")
            time.sleep(poll_interval)
            continue
        status_code = poll_response.status_code
        if status_code != 200:
            if 500 <= status_code < 600:
                logger.warning(f"MinerU服务端异常{status_code}，休眠后自动重试")
                time.sleep(poll_interval)
                continue
            else:
                raise RuntimeError(f"轮询请求失败，客户端异常{status_code}，请检查API_KEY与服务地址")
        poll_data = poll_response.json()
        logger.info(f"轮询接口返回{poll_data}")
        if poll_data["code"] != 0:
            raise RuntimeError(f"MinerU轮询接口异常，code：{poll_data['code']}，msg：{poll_data['msg']}")
        extract_results = poll_data["data"]["extract_result"]
        if not extract_results:
            logger.debug("暂无解析结果，继续轮询")
            time.sleep(poll_interval)
            continue
        task_state  = extract_results[0]["state"]
        if task_state == "done":
            full_zip_url = extract_results[0]["full_zip_url"]
            if not full_zip_url:
                raise RuntimeError("MinerU解析完成，但未返回有效的ZIP下载链接")
            logger.info("PDF解析任务完成，准备下载结果包")
            return full_zip_url
        elif task_state == "failed":
            raise RuntimeError("MinerU解析任务执行失败，请检查PDF文件是否损坏或内容异常")
        else:
            logger.debug(f"任务处理中，当前状态：{task_state}，继续轮询...")
            time.sleep(poll_interval)

@step_log("step_3_download_and_extract")
def step_3_download_and_extract(zip_url:str, output_dir_pbj:Path, stem:str):
    """
    步骤3：下载MinerU解析结果ZIP包并解压，提取目标MD文件（重命名统一规范）
    核心流程：下载ZIP → 清理旧目录并解压 → 查找MD文件（按优先级） → 重命名统一为PDF同名
    参数：zip_url-ZIP包下载链接；output_dir_obj-输出目录Path；pdf_stem-PDF无后缀纯名称
    返回：最终MD文件的字符串格式绝对路径
    异常：RuntimeError(下载失败)、FileNotFoundError(无MD文件)
    """
    # 1.下载zip_url对应的资源
    response = requests.get(zip_url, timeout=120)
    if response.status_code != 200:
        raise RuntimeError(f"zip下载失败，状态码{response.status_code}，响应内容")
    #2.保存zip文件
    zip_save_path = output_dir_pbj / f"{stem}_result.zip"
    zip_save_path.write_bytes(response.content)
    # 3.清理旧目录并解压zip包
    # 定义要解压的目录地址
    extract_target_dir = output_dir_pbj / stem
    if extract_target_dir.exists():
        shutil.rmtree(extract_target_dir)

    extract_target_dir.mkdir(parents=True,exist_ok=True)

    with zipfile.ZipFile(zip_save_path,'r') as zip_ref:
        zip_ref.extractall(extract_target_dir)

    #4.处理下md文件，统一姓名，并且返回md的字符串地址
    #获取全部文件
    md_file_list = list(extract_target_dir.rglob("*.md"))
    if not md_file_list or len(md_file_list) == 0:
        raise FileNotFoundError("未找到PDF对应的MD文件")
    target_md_file = None
    #先读取同名的
    for md_file in md_file_list:
        if md_file.stem == stem:
            target_md_file = md_file
            break
    if not target_md_file:
        for md_file in md_file_list:
            if md_file.name.lower() == "full.md":
                target_md_file = md_file
                break

    if not target_md_file:
        target_md_file = md_file_list[0]

    # 如果不是文件名需要重命名,方便后续处理
    # md文件名  二狗子.md  full.md  不知道.md
    # 统一改成  原文件名（stem）.md
    # 不是原名字的时候，我才重命名
    if target_md_file.stem != stem:
        #进行重命名
        # target_md_file.with_name(f"{stem}.md") 修改path对象 （不涉及文件操作） 返回结果是修改后path对象
        # target_md_file.rename(target_md_file.with_name(f"{stem}.md")) 修改磁盘中的文件名称（修改名称了） return 新的路径path
        target_md_file =target_md_file.rename(target_md_file.with_name(f"{stem}.md"))
        #最终的md文件获取绝对路径，并且返回字符串类型
    final_md_str_path = str(target_md_file.resolve())
    return final_md_str_path

if __name__ == "__main__":

    # 单元测试：验证PDF转MD全流程
    logger.info("===== 开始node_pdf_to_md节点单元测试 =====")

    from app.utils.path_util import PROJECT_ROOT
    logger.info(f"测试获取根地址：{PROJECT_ROOT}")

    test_pdf_name = os.path.join("doc", "Panda Pro系列打印机用户手册V1.04-20251029.pdf")
    test_pdf_path = os.path.join(PROJECT_ROOT, test_pdf_name)
    logger.info(f"文件在不在{test_pdf_path}")
    # 构造测试状态
    test_state = create_default_state(
        task_id="test_pdf2md_task_001",
        pdf_path=test_pdf_path,
        local_dir=os.path.join(PROJECT_ROOT, "output")
    )

    node_pdf_to_md(test_state)

    logger.info("===== 结束node_pdf_to_md节点单元测试 =====")