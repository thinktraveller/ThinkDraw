---
name: thinkdraw
description: 从完整 InChI 或标准英文名离线绘制单个或批量二维化学结构，输出 SVG、PNG、带坐标的 MOL 和可编辑的 ACS Document 1996 CDXML。Use for publication-style chemical structure drawing on Windows x64.
---

# ThinkDraw

本地实验版，适用于 Windows x64。解压后保留整个 `thinkdraw` 目录，使用随包的 Python、RDKit、Java 和 OPSIN。系统需已安装 Arial Regular。无需上传结构、连接外网或启动 ChemDraw。

安装时将完整的 `thinkdraw` 目录放入用户的 Skills 目录，确认 `thinkdraw/SKILL.md` 与 `thinkdraw/run.ps1` 同级。更新前保留旧目录，避免跨版本混放文件。在新会话中用 `$thinkdraw` 调用。安装前也可以直接运行脚本。随包依赖、来源、许可提示和文件摘要见 `bundle-manifest.json`。

## 单个结构

把用户提供的全部身份依据写入 UTF-8 JSON。优先使用完整 InChI，同时核对附带的标准英文名和分子式。名称可单独使用。只有分子式、InChIKey 或有歧义的简称时，请用户提供完整结构依据。请勿猜测缺失的立体或配位信息。

```json
{"mode":"daily","inchi":"InChI=1S/C2H6O/c1-2-3/h3H,2H2,1H3","name":"ethanol","formula":"C2H6O"}
```

通过本文件同目录的 `run.ps1` 运行。请求文件与尚不存在的输出目录均使用绝对路径。

```powershell
& '<skill directory>\run.ps1' '<request.json>' '<new output directory>'
```

成功后展示成图 PNG，返回 `final/structure.svg`、`.png`、`.mol`、`.cdxml` 以及 `result.json` 的链接。说明实际来源、名称回退原因和核对结果。`baseline/` 存放初始布局。请保留结果中记录的分辨率和坐标单位。

遇到 `needs_review` 时，说明冲突或歧义并询问缺失依据。遇到 `invalid_input`、`generation_failed` 或 `environment_error` 时，说明错误码和具体原因。以可读回且通过核对的四份文件为成功依据。

常用名可能无法解析。可用 `{"mode":"daily","name":"2-acetyloxybenzoic acid","formula":"C9H8O4"}` 试画。收到未解析的名称时，先索取系统命名或完整 InChI。保留用户给出的核验条件，避免为通过检查而删除冲突项。

## 批量与评测

批量输入为 UTF-8 JSONL，每行一份独立请求。调用 `run.ps1` 时追加 `-Batch`。读取 `batch.json`，按行号汇报。遇到 `incomplete` 时保留成功行的 `item-00001` 等目录，列出待核和失败行。请勿将成功行计为整批通过。

```powershell
& '<skill directory>\run.ps1' '<requests.jsonl>' '<new output directory>' -Batch
```

自主评测只接收 `mode=autonomous`、不透明的 `sample_id` 和完整 `inchi`。固定布局评测使用 `mode=fixed_layout`，另附获准的 `layout`、原子映射和导出条件。绘图时不查阅目标图。CDXML 已提供独立离线读回检查。原生编辑性需另行验证，若获准使用 ChemDraw，仅在临时副本上检查打开和选中结构对象。

自动布局遇到标签遮挡时可整图旋转，角度记录在 `layout.rules`。固定布局禁止自动旋转。其 `layout` 需给出 `unit=pt`、`y_axis=up` 或 `down`、按解析后原子编号给出的 `coordinates` 数组（含从 0 开始的 `atom_id` 及 `x`、`y`），以及 `export` 对象。导出条件需提供 `width_px`、`height_px`、`dpi`、`origin_pt`、`background` 和完整 ACS 1996 样式字段。可在日常绘图的 `result.json` 中查阅 `layout.final.canvas` 与 `layout.final.style` 的字段。缺少原始条件时请注明无法进行固定布局逐像素验收。
