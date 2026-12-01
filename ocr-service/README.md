# 本地 OCR 文档服务

服务使用 PP-DocLayoutV3 在 CPU 上检测版面，由 llama.cpp 运行 PaddleOCR-VL-1.6 的官方 F16 GGUF 和视觉投影。每次运行一个识别任务，PDF 按原页次序逐页处理。模型准备完成后，识别过程可以离线运行。

从监控系统的「效率工具 → OCR识别」进入 `/tools/ocr`。为每个文件选择原页，在原件上点击区域即可定位右侧结果。文字、表格和阅读顺序均可修改，局部重识别需点击「采用候选」才会写入修订。可导出当前文件或整批的 Word、Excel、Markdown 和 JSON。[工作台验收和样本](acceptance/WORKBENCH.md) · [识别质量与 8 GB CUDA 复跑方法](acceptance/README.md)

## 部署

Linux x86-64 GPU 主机需安装支持 CUDA 12.8 的 NVIDIA 驱动、Container Toolkit 及支持 `gpus` 的 Docker Compose。进入 `textile-device-monitor/` 后执行：

```bash
docker compose -f docker-compose.yml -f docker-compose.ocr.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.ocr.yml logs -f ocr-models ocr-adapter ocr-inference
```

已有 GPU 面积识别或其他 Compose 配置时，将 OCR 文件追加到原有的 `-f` 列表。升级使用过旧版 OCR 的安装时，先停止旧的 `textile-vllm` 和 `textile-glm-ocr-runtime` 容器，释放显存。仅使用基础 Compose 时 OCR 默认为关闭，叠加 OCR 配置后默认为启用。`OCR_ENABLED` 可显式覆盖，`OCR_SERVICE_URL` 可指向单独运行的适配服务。

`ocr-models` 从 Hugging Face 下载权重并校验 SHA-256，持久化到 `ocr_models` 卷。已有合格文件直接复用。可通过 `OCR_HF_ENDPOINT` 指定 Hugging Face 兼容镜像。离线主机可预先在联网机器运行 `python3 ocr-runtime/prepare_models.py /path/to/models`（仓库根目录），将目录内容复制到该卷，另行准备容器镜像。OCR 服务和推理接口通过 Compose 内部网络访问。

| 组件 | 固定版本 |
| --- | --- |
| [PaddleOCR-VL-1.6 GGUF 和投影](https://huggingface.co/PaddlePaddle/PaddleOCR-VL-1.6-GGUF/tree/511b09642bb324401f15f97cc23bc67e8f0a291d) | `511b0964` |
| [PP-DocLayoutV3](https://huggingface.co/PaddlePaddle/PP-DocLayoutV3/tree/241f8bdfc77a7c7bee915a5057aaee58c235a8d3) | `241f8bdf` |
| llama.cpp | b12888，Compose 固定官方 CUDA 12 镜像摘要 |
| CPU 版面推理 | PaddleOCR 3.7.0、PaddleX 3.7.2、PaddlePaddle 3.3.1 |

## 任务保留与升级

业务后端用 PostgreSQL 保存批次与修订，用 `ocr_data` 卷保存原件、页结果与校正图。同一浏览器可从「最近 7 天」继续操作。批次完成或保存修订时，保留时间从该时刻重新计算；浏览器本地存储保存访问标识。模型停机期间可通过业务后端查看、修改与导出已有结果。

升级旧版时，若要保留旧容器临时目录中的材料，请先备份 `OCR_UPLOAD_DIR` 和 `OCR_OUTPUT_DIR`（旧默认值为 `/tmp/ocr_uploads`、`/tmp/ocr_outputs`）。将已保存的产物迁入卷内对应目录后，旧任务可凭此前的任务 ID 读取仍存在的内容。现有自定义存储目录应使用匹配的持久挂载。

## 本机运行

使用 Python 3.11 创建虚拟环境，安装 `ocr-service/requirements.txt`。在仓库根目录运行：

```bash
python3 ocr-runtime/prepare_models.py /path/to/models
llama-server \
  -m /path/to/models/PaddleOCR-VL-1.6-GGUF/PaddleOCR-VL-1.6-GGUF.gguf \
  --mmproj /path/to/models/PaddleOCR-VL-1.6-GGUF/PaddleOCR-VL-1.6-GGUF-mmproj.gguf \
  --alias paddleocr-vl-1.6 --ctx-size 8192 --parallel 1 --temp 0 --port 8080
```

上述单模型命令支持常规解析。需要 Spotting 时，复制仓库的 `ocr-runtime/models.ini`，将其中的 `/models/` 前缀替换为本机权重目录，用 `llama-server --models-preset /path/to/models.ini --models-max 1 --host 127.0.0.1 --port 8080` 启动。两个别名共用识别权重，分别加载普通或定位专用视觉投影。用路由器启动时在下方适配器环境中设置 `OCR_ROUTER_MODE=true`。

在另一个终端使用同一环境启动适配服务：

```bash
cd ocr-service
OCR_ENHANCED_MODELS_DIR=/path/to/models \
OCR_LAYOUT_MODEL_DIR=/path/to/models/PP-DocLayoutV3 \
OCR_VLM_URL=http://127.0.0.1:8080/v1 PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True \
python -m uvicorn app.main:app --host 127.0.0.1 --port 5002 --workers 1
```

## 接口

- `GET /health` 在 CPU 版面模型与识别服务就绪时返回 HTTP 200、`status=ready`。初始化中或发生故障时返回 HTTP 503，`status` 为 `loading` 或 `error`，`message` 给出原因。
- `POST /v1/ocr/parse` 接受 multipart 文件，以及可选的 `page_range`、`note`、`output_format` 字段。PDF 页码从 1 开始。结果包含 `markdown_text` 和 `json_data.pages`，每个元素带原始 `page_number`、该页从布局分析到结果组装的耗时 `processing_seconds`、`data.width`、`data.height` 和按阅读顺序排列的 `data.blocks`。块包含 `label`、`content`、`bbox_2d`，表格内容保留 HTML 单元格结构。
- Markdown 在插图位置内嵌 JPEG 缩略图并保留图注，下载单个 Markdown 文件即可离线查看。缩略图长边最多 800 像素，单张最多 128 KiB，单个文件最多内嵌 4 MiB 的 JPEG 数据。超出预算的插图显示文字提示。Word 导出继续按检测框从原页裁图。
- `POST /v1/ocr/parse-stream` 返回 NDJSON，每次发送一页识别结果，最后发送文档结构建议。选择方向校正或 UVDoc 展平时同时返回校正页，区域标记使用校正图像素。
- `POST /v1/ocr/region` 用选区生成文字、表格、公式、图表、印章或 Spotting 候选。前端通过业务后端裁切相应的原页或校正页。Spotting 提供逐段识别文字及四点坐标。
- 常规识别的检测框与源图片像素对齐。PDF 坐标对应原页按 2 倍渲染的像素，和后端导出 DOCX 的取图尺度一致。较长边默认缩至 3072 像素识别，再将框映射回上述坐标。
- `OCR_ADAPTER_MAX_UPLOAD_MB` 默认 30，`OCR_ADAPTER_MAX_PDF_PAGES` 默认 30，`OCR_MAX_PAGE_SIDE` 默认 3072。
