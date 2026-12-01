# 单卡 8 GB CUDA 现场验收

在与部署配置一致的 Linux 验收机上运行，使用该机的 `nvidia-smi`、Docker CLI 和 Python 3。独占测试应从面积模型尚未占用显存的状态开始。请预留仅运行本次样本的时段，确保提供的本机网页或后端地址与接受采样的容器属于同一部署。脚本会提交 OCR 测试任务、导出结果，并通过已运行的面积服务加载模型、反复识别给定样图。启动、停止、重新配置生产服务均由部署流程另行管理。

从仓库根目录执行以下命令。将 URL、样图及已部署的模型名和权重文件换成现场值，输出目录应为新路径。

```bash
python3 ocr-service/acceptance/cuda_check.py \
  --url http://127.0.0.1 \
  --area-image /data/test/area-sample.jpg \
  --model-name '棉-粘纤' --model-file b_cv_1.3.pth \
  --output-dir /tmp/textile-ocr-cuda-run-01
```

脚本通过 Compose 的 `ocr-inference` 服务标签识别 llama.cpp 容器。存在多套部署时使用 `--ocr-container` 指定对应的容器。默认在 `textile-area-infer` 内请求 `127.0.0.1:9001/v1/infer` 并访问同一 Compose 网络的 `ocr-inference:8080/slots?model=paddleocr-vl-1.6`。可用 `--area-container`、`--area-url` 和 `--slots-url` 适配服务名或端口；这些 URL 从面积容器内解析。

## 结果判读

- `solo-benchmark.json` 和 `concurrent-benchmark.json` 分别记录两轮的 OCR 识别、页码、合并表格和导出结果，同名 `-artifacts` 目录保留下载的文件。两轮使用相同的 `benchmark.py` 和验收样本，识别字段、字符错误率及耗时可直接对照。
- `cuda-report.json` 包含每轮耗时、benchmark 退出码、显存采样峰值、GPU 利用率、容器 PID 和显存分配。默认每轮查询后间隔 0.5 秒，可用 `--interval` 调整。峰值是实际采到的最大值。单卡容量范围为 7500–8300 MiB，独占轮次要求 GPU 计算进程都来自 OCR 容器。
- 并发轮次先执行一次面积推理预热，再连续请求真实的 `/v1/infer`。每次都检查返回的 `effective_device` 为 CUDA、渲染图存在，并记录服务器及客户端耗时。并行采集 llama.cpp 的活动推理槽。当一次活动槽查询的完整往返落入面积服务处理时间内时，才计为一次重叠请求。它验证两项推理请求同时执行；CUDA 内核是否在同一时钟周期运行需要 GPU profiler 观测。
- 进程身份、显存使用、有效任务、重叠证据或任一轮退出码不符合要求时，脚本返回非零，原因写入 `errors`。如返回报告显示独占轮次已存在面积或其他 GPU 计算进程，应在可独占的验收环境重新运行。

脚本逻辑测试使用可控的 GPU 采样和独立子进程，可以在没有 NVIDIA 设备的开发机上运行。

```bash
python3 -m unittest discover -s ocr-service/acceptance -p test_cuda_check.py
```
