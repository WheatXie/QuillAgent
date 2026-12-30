# 全文诊断的本地材料

从仓库根目录运行。程序只读取本机资料。使用原环境 Python 3.13.15 和 PyMuPDF 2.1。其他版本可能改变非目标页面的文本，四个材料指纹中任一不符就中止，不要在漂移后的文本上复用冻结成绩。

- PDF 在 study/benchmarks/industry-v1/library 下，按领域名和 P 编号组织。refs.json 给出 85 份 PDF 的 SHA-256、页数和领域。
- questions.json 保存问题、人工可读的合成短答案、类别、引文在锚点内的起始偏移、长度和引文 SHA-256。引文正文通过本机 PDF 复原。短答案仅为复原已登记输入文件所需，检索及切片只读取 q。
- pages.py 复用原始规范化方法和固定种子选段，恢复全部页面、来源、锚点和核验题。页码从 1 开始，页内偏移从 0 开始，区间右开，单位为规范化后的 Unicode 字符。
- 先设定环境变量 E5_DIR（含 tokenizer.json、model_quantized.onnx）和 RAG_PACKAGES（隔离安装 tokenizers 0.21.4、numpy 2.5.4、onnxruntime 1.32.0 的模块目录，本机已有的模块无需重复准备）。模型指纹由 rag-protocol.v1.json 校验。冻结的 rag-choice.json 提供词法权重。
- 在下列命令中将 work 指向全新的本地工作目录。该目录将生成含有原文的中间文件和向量，勿入库。重建不会自动替换 eval/baselines 中的冻结记录。

```sh
work=$HOME/folio-rag-transfer-run
backend/.venv/bin/python study/benchmarks/rag-v3/source/pages.py "$work/inputs"
PYTHONPATH="$RAG_PACKAGES:backend/src:eval" backend/.venv/bin/python eval/rag_transfer_rebuild.py "$work/inputs" "$E5_DIR" "$work/results"
PYTHONPATH=eval backend/.venv/bin/python -S -c 'import json,sys,rag_transfer; from pathlib import Path; print(json.dumps(rag_transfer.replay(Path(sys.argv[1]))))' "$work/results/rag-transfer.json"
# 仅复算仓库内已经冻结的位置与统计量
backend/.venv/bin/python -S eval/rag_transfer.py
```

冻结结果每题的 target 为 [页标识, 起始, 结束]。top 为各系统前五窗在题内 windows 的索引。每个窗口记录 [论文:页:窗起点, 窗长, 问题切片相对起点, 全窗估算 token, 前缀估算 token, 问题切片估算 token]。源文内容只在本机从 PDF 复原。
