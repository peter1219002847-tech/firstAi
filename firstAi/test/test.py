# from modelscope.hub.snapshot_download import snapshot_download
#
# # 下载模型到当前目录下的 models/bge-m3 文件夹
# model_dir = snapshot_download('BAAI/bge-m3', cache_dir='D:/ai_models/modelscope_cache/models')
# print(f"模型已下载到: {model_dir}")

from pymilvus import MilvusClient

# 连接本地的 Milvus 服务
client = MilvusClient(uri="http://localhost:19530")

# 打印一下版本，确认连接成功
print(client.get_server_version())

