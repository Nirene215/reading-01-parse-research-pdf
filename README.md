# 阅读01｜文献文档解析 · 参赛作品

把科研 PDF 解析成带物理页码、坐标与证据的结构化结果，并如实处理无文字层页、跨页表格与公式符号。

本仓库是「玻尔 AI 产品挑战赛」**阅读01｜文献文档解析** 赛题的参赛作品（challenge `product-arena-08-3027d350`）。
仓库根目录的 [`SKILL.md`](SKILL.md) 就是技能入口，脚本、参考文档与示例全部在本仓库内。

## 目录

| 路径 | 内容 |
|---|---|
| `SKILL.md` | 技能入口：触发条件、调用流程、输入输出、异常处理 |
| `references/` | 方法、数据格式/字段字典、调用说明 |
| `scripts/` | 可离线运行的解析/校验/导出脚本 |

## 本版改进

- 无可用文字层的页面不再被跳过：保留图像块 + 页码 + 坐标，渲染成功时附 PNG 预览路径
- 新增 `table_continuation_proposal.json`：相邻页疑似续表候选（保留各自页码与表格 ID，不自动拼接）
- 新增 `formulas.json`：公式候选的原始字符、字体、字号、坐标，无法映射的字符标记 `unreadable`
- `run_case.py` 直接产出契约级 `result.json` + `coverage.json` + `run_state.json`，覆盖页/块/表/公式统计
- 页级覆盖率：skipped / no_text_layer / unmapped 字段逐页可定位

## 使用

Python 3.10+；PDF 解析依赖见 `requirements.txt`（pdfplumber/pypdf）。

```bash
python -B -m unittest discover -s tests -v   # 本地回归
```

具体命令、参数与字段说明见 [`references/usage.md`](references/usage.md)。

## 验证

- 本地回归 **36 项全部通过**；
- 提交包从独立目录重新解压后验证过调用与文件完整性；
- 正式评测案例由平台统一运行，本仓库**不含**预制答案或正式测试输出。

## 边界（明确未做）

- OCR 未内置（只报告能力并保留图像与坐标，不猜写文字）
- 跨页表格只给候选提案，需对照原页确认
- 公式保留字符与坐标，不做 LaTeX 语义还原

## 说明

- 作品为个人参赛提交，仅用于本次比赛与后续可复用；引用的第三方库版权归原作者。
- 仓库公开可匿名访问，评审无需登录即可打开并定位到 `SKILL.md`。
