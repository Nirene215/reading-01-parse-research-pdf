# 使用、资源来源与最小示例

## 安装与路径

将 `submission/` 的内容放入平台 `/app/submission/`，根下必须直接可见 `SKILL.md`。平台将其安装为 `/skills/weekly-skill/`。在本地也可将整个提交目录作为普通 Skill 使用；脚本不依赖当前工作目录。

运行依赖为 Python 3.10+ 和 `requirements.txt`。测试环境：Python 3.12、pdfplumber 0.11.9、pypdf 6.21.4、pdfminer.six 20251230、pypdfium2 5.13.0、Pillow 13.0.0。跨平台安装需由 pip 根据目标系统选择 wheel；若平台固定镜像版本不同，先检查能力，不修改平台固定镜像来伪造可比结果。字体和 Tesseract 非打包资源；`--ocr` 只检测能力，不执行识别，也不会自动下载引擎或语言包。

依赖来源：pdfplumber（https://github.com/jsvine/pdfplumber，MIT）、pdfminer.six（https://github.com/pdfminer/pdfminer.six，MIT）、pypdfium2（https://github.com/pypdfium2-team/pypdfium2，按其项目许可）。各第三方库按其原许可使用，不在本提交中复制二进制或库源码。本文路径仅指公开项目来源，不代表已联网安装。

## 最小调用示例（合成示例，不是正式案例）

输入 `case.json` 示例：

```json
{
  "case_id": "synthetic-demo",
  "materials": [{"path": "synthetic.pdf"}],
  "output_contract": {
    "type": "object",
    "properties": {
      "case_id": {"type": "string"},
      "status": {"type": "string"},
      "sections": {"type": "array"},
      "sources": {"type": "array"},
      "uncertainty": {"type": "array"},
      "changes": {"type": "array"}
    },
    "required": ["case_id", "status", "sections", "sources", "uncertainty", "changes"]
  }
}
```

示例任务 `task.md`：按页面结构提取合成 PDF，给出章节和原文证据；无法识别内容明确标记。

```bash
python /skills/weekly-skill/scripts/run_case.py \
  --case /input/case.json --task /input/task.md \
  --pdf /input/synthetic.pdf --render
```

实际启动产物：`/app/output/result.json`（含未知值的部分结果骨架）、`run_state.json`、`documents/*/document.json`、`document.md` 和启用渲染后的页面图像。Agent 检查文档和图像后填完契约。

`run_case.py --pdf` 的相对路径与材料声明中的相对路径均以 `case.json` 所在目录为基准；直接解析命令 `pdf_extract.py --input` 的相对路径以当前工作目录为基准。路径存在歧义时传实际绝对路径。`environment/resources.yaml` 中的路径由 Agent 按声明所在目录解析后显式传入。

最终结果片段**仅示意字段关系，不是实际提取或评测输出**：

```json
{
  "case_id": "synthetic-demo",
  "status": "partial",
  "sections": [],
  "sources": [],
  "uncertainty": ["此处仅展示格式；实际字段必须由运行产生的证据填写"],
  "changes": []
}
```

不提交该示例的固定答案。无需自带三个正式测试案例或白板。自有合成样例只用于开发验证，与提交资源分离。

## 依赖与可复用性检查

```bash
python -c "import pdfplumber, pypdf; print(pdfplumber.__version__, pypdf.__version__)"
python /skills/weekly-skill/scripts/pdf_extract.py --help
python /skills/weekly-skill/scripts/run_case.py --help
```

提交资源不超过 50 个 UTF-8 文本文件，每文件不超过 500KB，总计不超过 2MB，不含符号链接。不要把 PDF、PNG、ZIP、缓存、正式案例答案或本地测试输出放入 `submission/`。

## 公开链接与维护

GitHub 公开链接属于题面额外加分材料。取得用户实际仓库地址并完成授权发布后，才在提交根目录创建 `GITHUB_URL.txt`，第一行填真实链接，必要时第二行填作品相对目录；未公开时不得捏造或用占位链接冒充有效提交。

发布前在未登录浏览器核验链接可访问。当前工作流只完成本地作品，不自动调用比赛提交 API、创建外部仓库或发送凭证。

维护版本：0.1.0，2026-11-25。改进时根据实际失败版式补充回归样例，并保留适用边界。
