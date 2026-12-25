[한국어](https://github.com/sxa-lab/openhanji/blob/develop/README.md) | [English](https://github.com/sxa-lab/openhanji/blob/develop/README.en.md) | [中文](https://github.com/sxa-lab/openhanji/blob/develop/README.zh.md) | [许可证](https://github.com/sxa-lab/openhanji/blob/develop/LICENSE) | [声明](https://github.com/sxa-lab/openhanji/blob/develop/NOTICE)

[![PyPI version](https://badge.fury.io/py/openhanji.svg)](https://badge.fury.io/py/openhanji)
[![Python Version](https://img.shields.io/pypi/pyversions/openhanji.svg)](https://pypi.org/project/openhanji/)
[![Tests](https://github.com/sxa-lab/openhanji/actions/workflows/ci.yml/badge.svg)](https://github.com/sxa-lab/openhanji/actions/workflows/ci.yml)
[![Downloads](https://static.pepy.tech/badge/openhanji)](https://pepy.tech/project/openhanji)
[![ReadTheDocs](https://img.shields.io/readthedocs/openhanji?label=ReadTheDocs)](https://openhanji.readthedocs.io/)

# OpenHanji

Python HWP/HWPX 文档解析库。

将文档读取为结构化模型，导出 JSON、Markdown 或纯文本。
无需安装 Hancom Office 或外部转换器。

[*Hanji*](https://simple.wikipedia.org/wiki/Korean_paper)（한지）的字面意思是“韩国的纸”。*Han*（한）代表“韩国”，*ji*（지）意为“纸”。欢迎使用 OpenHanji！

## 安装

| 版本 | 发布状态 | 支持格式 |
| --- | --- | --- |
| `0.1.1` | 尚未发布 | HWP 5.x、HWPX |
| `0.1.0` | 已发布 | HWPX |

安装已发布的包：

```bash
pip install openhanji
```

在克隆的源码仓库中安装：

```bash
pip install .
```

## Python

```python
import openhanji

doc = openhanji.open("report.hwp")  # 也支持 .hwpx
print(doc.to_text())
print(doc.to_markdown())
print(doc.to_json(schema_version=2))
print(doc.report.status)

for table in doc.iter_tables():
    for row in table.rows:
        print([cell.text for cell in row.cells])
```

`doc.blocks` 是正文的平铺视图。`Section.blocks` 保留原始归属结构；
`doc.walk()` 和递归迭代器包含单元格、注释和题注内部内容。
JSON 模式 2 保留归属关系、原始元数据、资源引用和提取报告。
为兼容现有消费者，`to_json()` 的默认值是模式 1。

## CLI

```bash
openhanji extract report.hwpx --stdout
openhanji extract report.hwp --format json --schema-version 2 --out report.json
openhanji extract ./inputs --types hwp,hwpx --out ./output
openhanji info report.hwp
openhanji inspect report.hwp
```

标题默认根据显式结构信息识别。`--heading-detection none` 禁用标题识别并保留列表。
`--with-images` 加载受支持的图片字节。

## 支持范围

读取 HWP 5.x 和 HWPX 中受支持的文本、表格、注释、绘图对象、图表和元数据。
不支持的内容和可恢复的错误会记录在诊断信息中。
文件损坏且无法恢复、使用不支持的保护方式或超出资源限制时，解析会失败。
不提供 OCR、页面渲染或文档创建和编辑。参阅[支持范围](https://github.com/sxa-lab/openhanji/blob/develop/docs/formats.md)。

[快速开始](https://github.com/sxa-lab/openhanji/blob/develop/docs/usage.md) · [CLI](https://github.com/sxa-lab/openhanji/blob/develop/docs/cli.md) · [API](https://github.com/sxa-lab/openhanji/blob/develop/docs/api/index.md) ·
[贡献指南](https://github.com/sxa-lab/openhanji/blob/develop/docs/contributing.md)

## 许可证

Apache 2.0 © [SxA Lab](https://github.com/sxa-lab)。参阅 [NOTICE](https://github.com/sxa-lab/openhanji/blob/develop/NOTICE)。
