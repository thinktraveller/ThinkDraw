---
name: thinkdraw
description: 在 Windows x64 从完整 InChI 或标准英文名绘制单个或批量二维分子结构。首次使用可选择下载源并自动配置项目内环境，随后离线绘图。默认按元素着色，同时生成 SVG、PNG、二维 MOL 和可编辑的 ACS Document 1996 CDXML，按文件格式分目录交付。可指定黑白或只导出所需格式。
---

# ThinkDraw

本地实验版，适用于 Windows x64。解压时保留整个 `thinkdraw` 目录，放入宿主的 Skills 目录后在新会话中用 `$thinkdraw` 调用，也可直接运行 `run.ps1`。需要 PowerShell、Arial Regular 和首次下载用的 Windows `curl.exe`。无需自行安装 Python、Java、Conda 或 ChemDraw。结构和绘图结果始终在本地处理。

## 首次使用和环境恢复

1. 选择当前绘图项目的根目录作为 `-ProjectRoot`，保持各次调用一致。没有明确项目时使用当前工作区根目录。不要选共享 Skill 目录、用户主目录、临时请求目录或每次变化的输出目录。脚本省略此参数时使用当前工作目录。
2. 宿主调用时带 `-NoPrompt`，直接运行原绘图请求。入口优先检测完整离线包的 `runtime/`，其次校验项目的 `.thinkdraw/`。已有可用环境会直接绘图。不要提前询问下载源。
3. 仅当返回 `code=source_required`（退出码 2）且允许联网时，在对话中询问用户「本项目需要下载约 93 MiB 的 ThinkDraw 依赖，安装后约占 213 MiB。使用国内镜像、官方源，还是取消？」同时说明实际的项目路径。如果用户已为本次安装明确选源，直接沿用。国内镜像使用华为云和阿里云，官方源使用 Python 官网、PyPI 和 Maven Central。分别在原命令后添加 `-Source mirror` 或 `-Source official`，保留请求、输出目录和 `-Batch` 等参数。等待安装完成，脚本会自动继续绘图。用户取消或未选择时停止下载，不替用户选择或自动切源。
4. 依赖的版本和 SHA-256 见 `runtime.lock.json`。下载失败后可使用同一命令重试，已验证的文件可以复用。不要绕过哈希、TLS 或隔离检查。环境损坏时会重新询问，修复成功后旧副本留在该项目的 `.thinkdraw/damaged-*`。更新 Skill 时保留项目内的环境。不要将 `.thinkdraw/` 加入版本库或交付文件。

终端直接运行时可省略 `-NoPrompt`，缺少环境时按提示选择。只读检查使用 `-Check`，仅安装或验证使用 `-Setup`，禁止下载使用 `-Offline`。完整离线包的清单见 `bundle-manifest.json`。

## 选择颜色和格式

日常绘图时直接按以下规则构造请求，无需用户先选择颜色或格式。

- **用户没有明确限定输出格式时，单个结构和批量中的每个结构都必须同时生成并交付 SVG、PNG、二维 MOL 和可编辑的 CDXML。** 此时省略 `formats`。仅展示预览图或缺少 CDXML 都不算完成。不要根据输入扩展名、用途或结构复杂度自行缩减格式。
- 默认使用 ChemDraw 23.1.1.3 的 By Element 配色。SVG、PNG、CDXML 的原子标签和电荷按元素着色，键线及无专色的元素用黑色。MOL 记录化学结构及二维坐标，不写入显示配色。
- 用户要求不着色、黑白或单色时设置 `"color": false`。只指定格式时保留默认着色，只指定颜色时保留全部四种格式。
- 用户指定输出格式时，把明确要求的格式写入 `formats` 数组，如 `"formats": ["png", "cdxml"]`。格式名不区分大小写。不要为预览额外导出未请求的文件。
- 一个请求绘制一个结构，可含盐或多个组分。批量绘图逐项输出。目前不支持反应式、机理弯箭、条件标注或多步路线的自动复现。

## 单个结构

把用户提供的全部身份依据写入 UTF-8 JSON。优先使用完整 InChI，同时核对附带的标准英文名和分子式。名称可单独使用。只有分子式、InChIKey 或有歧义的简称时，请用户提供完整结构依据。请勿猜测缺失的立体或配位信息。

```json
{"mode":"daily","inchi":"InChI=1S/C2H6O/c1-2-3/h3H,2H2,1H3","name":"ethanol","formula":"C2H6O"}
```

若用户只要黑白 CDXML，可写为

```json
{"name":"ethanol","color":false,"formats":["cdxml"]}
```

通过本文件同目录的 `run.ps1` 运行。请求文件与尚不存在的输出目录均使用绝对路径。

```powershell
& '<skill directory>\run.ps1' '<request.json>' '<new output directory>' -ProjectRoot '<project root>' -NoPrompt
```

## 按格式交付

**最终文件、压缩包和回复中的链接均按文件格式归类。** 交付目录是输出根目录下的 `deliverables/`。按实际生成的格式提供文件或文件夹链接，打包时保留格式子目录。只有选中 PNG 时才展示 PNG 预览。说明实际来源、名称回退原因和核对结果。

| 格式 | 单个结构 | 批量示例（第 1 行） |
| --- | --- | --- |
| CDXML | `CDXML/structure.cdxml` | `CDXML/item-00001.cdxml` |
| MOL | `MOL/structure.mol` | `MOL/item-00001.mol` |
| PNG | `PNG/structure.png` | `PNG/item-00001.png` |
| SVG | `SVG/structure.svg` | `SVG/item-00001.svg` |

单次读取 `result.json`，批量读取 `batch.json` 的成功行。按 `output_options` 核对 `deliverables` 中相对输出根目录的路径，并用对应 `result.json` 的 `files` 中 `final/structure.*` 摘要检查交付文件。保留 `baseline/`、`final/` 和逐行目录供复核，不要把底图和逐行副本混入交付包。请保留记录中的分辨率和坐标单位。

遇到 `needs_review` 时，说明冲突或歧义并询问缺失依据。遇到 `invalid_input`、`generation_failed` 或 `environment_error` 时，说明错误码和具体原因。所有选定格式均导出且通过核对后才算成功。

常用名可能无法解析。可用 `{"mode":"daily","name":"2-acetyloxybenzoic acid","formula":"C9H8O4"}` 试画。收到未解析的名称时，先索取系统命名或完整 InChI。保留用户给出的核验条件，避免为通过检查而删除冲突项。

## 复杂结构和 CDXML

自动布局会检查原子间距、原子与非相连键的距离以及可能隐去碳原子的近共线单键，必要时尝试环模板或 CoordGen。查看 `layout.method` 与 `layout.fallbacks` 了解选择原因。CDXML 会尽量避免楔键连接两个立体中心，改用同一中心的其他单键并重算楔键方向。固定坐标发生冲突时报告原子编号，禁止自行重排。

处理外部拼版或缩放后的 CDXML 时，单图通过不能代替整页核对。检查最终尺寸下的重叠、共线和楔键，逐片段核对连接关系、电荷和立体构型。保留化学解释和警告，不要用隐藏警告、删除立体信息或改成图片来消除红标。离线读回与 ChemDraw 原生验证分开报告，未做原生验证时明确说明。

## 批量与评测

批量输入为 UTF-8 JSONL，每行一份独立请求。将整批指定的 `color` 或 `formats` 写入每个适用的请求，单行有明确要求时按该行要求处理。调用 `run.ps1` 时追加 `-Batch`。读取 `batch.json`，按行号汇报。遇到 `incomplete` 时保留成功行的 `item-00001` 等目录，列出待核和失败行。请勿将成功行计为整批通过。

```powershell
& '<skill directory>\run.ps1' '<requests.jsonl>' '<new output directory>' -Batch -ProjectRoot '<project root>' -NoPrompt
```

自主评测只接收 `mode=autonomous`、不透明的 `sample_id` 和完整 `inchi`，沿用默认着色及全部四种格式。固定布局使用 `mode=fixed_layout`，另附获准的 `layout`、原子映射和导出条件。固定布局可在请求顶层指定 `color` 和 `formats`，正式评测保留四格式。绘图时不查阅目标图。CDXML 已提供独立离线读回检查。原生编辑性需另行验证，若获准使用 ChemDraw，仅在临时副本上检查打开和选中结构对象。

自动布局遇到标签遮挡时可整图旋转，角度记录在 `layout.rules`。固定布局禁止自动旋转。其 `layout` 需给出 `unit=pt`、`y_axis=up` 或 `down`、按解析后原子编号给出的 `coordinates` 数组（含从 0 开始的 `atom_id` 及 `x`、`y`），以及 `export` 对象。导出条件需提供 `width_px`、`height_px`、`dpi`、`origin_pt`、`background` 和完整 ACS 1996 样式字段。可在日常绘图的 `result.json` 中查阅 `layout.final.canvas` 与 `layout.final.style` 的字段。缺少原始条件时请注明无法进行固定布局逐像素验收。
