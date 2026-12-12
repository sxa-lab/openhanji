[한국어](README.md) | [English](README.en.md) | [中文](README.zh.md) | [라이선스](LICENSE) | [고지사항](NOTICE)

[![PyPI version](https://badge.fury.io/py/openhanji.svg)](https://badge.fury.io/py/openhanji)
[![Python Version](https://img.shields.io/pypi/pyversions/openhanji.svg)](https://pypi.org/project/openhanji/)
[![Tests](https://github.com/sxa-lab/openhanji/actions/workflows/ci.yml/badge.svg)](https://github.com/sxa-lab/openhanji/actions/workflows/ci.yml)
[![Downloads](https://static.pepy.tech/badge/openhanji)](https://pepy.tech/projects/openhanji?timeRange=threeMonths&category=version&includeCIDownloads=true&granularity=weekly&viewType=line&versions=Total%2C0)
[![ReadTheDocs](https://img.shields.io/readthedocs/openhanji?label=ReadTheDocs)](https://openhanji.readthedocs.io/)

# OpenHanji

Python HWP/HWPX 문서 파싱 라이브러리.

문서를 구조화된 모델로 읽고 JSON, Markdown, 일반 텍스트로 내보냅니다.
한컴오피스나 외부 변환기를 설치할 필요가 없습니다.

[*한지*](https://simple.wikipedia.org/wiki/Korean_paper)는 문자 그대로 “한국의 종이”를 뜻합니다. *한*은 “한국”을, *지*는 “종이”를 의미합니다. OpenHanji에 오신 것을 환영합니다!

## 설치

| 버전 | 배포 상태 | 지원 형식 |
| --- | --- | --- |
| `0.1.0` | 배포됨 | HWPX |
| `0.1.1` | 개발 중 | HWP 5.x, HWPX |

배포된 패키지 설치:

```bash
pip install openhanji
```

복제한 소스 저장소에서 설치:

```bash
pip install .
```

## Python

```python
import openhanji

doc = openhanji.open("report.hwp")  # .hwpx도 지원
print(doc.to_text())
print(doc.to_markdown())
print(doc.to_json(schema_version=2))
print(doc.report.status)

for table in doc.iter_tables():
    for row in table.rows:
        print([cell.text for cell in row.cells])
```

`doc.blocks`는 본문 블록의 평탄화된 뷰입니다. `Section.blocks`는 원본 소유 구조를,
`doc.walk()`와 재귀 순회 메서드는 셀·주석·캡션 내부 내용까지 제공합니다.
JSON 스키마 2는 소유 관계, 원본 메타데이터, 리소스 참조와 추출 보고서를 보존합니다.
기존 소비자를 위한 `to_json()` 기본값은 스키마 1입니다.

## CLI

```bash
openhanji extract report.hwpx --stdout
openhanji extract report.hwp --format json --schema-version 2 --out report.json
openhanji extract ./inputs --types hwp,hwpx --out ./output
openhanji info report.hwp
openhanji inspect report.hwp
```

제목은 기본적으로 명시적 구조 정보로 판별합니다. `--heading-detection none`은
목록을 유지하고 제목 판별만 끕니다. `--with-images`는 지원되는 이미지 바이트를 읽습니다.

## 지원 범위

HWP 5.x와 HWPX의 지원되는 텍스트, 표, 주석, 그리기 개체, 차트와 메타데이터를
읽습니다. 미지원 내용은 진단에 기록하며, 손상·보호·리소스 한도 초과 입력은 오류를
발생시킵니다. OCR, 페이지 렌더링, 문서 생성·편집은 제공하지 않습니다.
[지원 범위](docs/formats.md)를 확인하세요.

[시작하기](docs/usage.md) · [CLI](docs/cli.md) · [API](docs/api/index.md) ·
[기여 안내](docs/contributing.md)

## 라이선스

Apache 2.0 © [SxA Lab](https://github.com/sxa-lab). [NOTICE](NOTICE) 참조.
