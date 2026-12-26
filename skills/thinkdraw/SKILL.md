---
name: thinkdraw
description: 在 Windows x64 从完整 InChI 或标准英文名绘制单个或批量二维分子结构，并支持从文献原图经过文字化、盲绘和双图审阅的三代理闭环。首次使用可选择下载源并自动配置项目内环境，随后离线绘图。默认按元素着色，同时生成 SVG、PNG、二维 MOL 和可编辑的 ACS Document 1996 CDXML，按文件格式分目录交付。可指定黑白或只导出所需格式。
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

通过本文件同目录的 `run.ps1` 运行。请求文件与尚不存在的输出目录均使用绝对路径。输出目录必须由脚本创建，不要预先创建目录，否则入口会返回 `runtime_error`。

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

## 文献原图的三代理对抗式闭环

文献 PDF、扫描图或截图需要复现其中的单个化学结构时，宿主可采用 A、B、C 三个相互隔离的角色。这个闭环用于发现身份错误和版式误判，不会把反应方案自动扩展成 ThinkDraw 不支持的反应绘图。

### A 负责原图文字化

- A 只读取获准的 PDF 或图片，并记录来源文件、页码、图号、裁剪框和可回查的原图路径。输出放在项目的 `_verify/` 下，不把原图或私有附件写入技能包。
- A 为每个候选结构建立一条记录，至少包含纯文字骨架描述、标准英文名或命名候选、完整 InChI、标准 SMILES、分子式、组分数、形式电荷、同位素、明确的立体信息和未决字段。每个字段都标明来自原图、由标识符推导，或仍需人工核对。
- 原图没有显示的构型、电荷、同位素或配位关系不得由 A 补猜。结构身份不完整时将状态设为 `needs_review`，B 不得用名称或分子式替代缺失的连接关系。
- Scheme、反应箭头、条件、收率和标题属于版式元数据。A 必须把它们与单分子结构分开，并明确指出 ThinkDraw 只能接收其中的结构请求。

建议的 A 报告记录如下。实际文件可以是 Markdown，但字段含义保持一致。

```json
{
  "source": {"path": "绝对路径", "page": 5, "figure": "Scheme 4", "bbox": [0, 0, 100, 100]},
  "structure_id": "3a",
  "text": "neutral single component ...",
  "identifiers": {"inchi": "InChI=1S/...", "smiles": "...", "name": "...", "formula": "C13H14O"},
  "observed": {"stereo": "unspecified", "charge": "none", "components": 1},
  "uncertainties": [],
  "status": "ready_for_blind_draw"
}
```

### B 只接收 A 的描述并盲绘

- B 只读取 A 的报告和本技能规则，不读取原始图像。这样可以区分结构描述错误与模型直接临摹原图的情况。若 B 曾经读取原图，必须在报告中声明，结果只能作为非盲绘基线。
- 交给 B 的副本只保留不透明编号和化学身份字段。出处、裁片、画面方向、文字缩写位置和评审意见留给 C。规则复画时复用原始请求，另存新目录并核对底图摘要，避免把输入变化误算为规则效果。
- 绘图和环境检查统一走 `run.ps1`。需要用 Python 独立读回时，在已有的分析环境中执行 `python -B`，禁止写入字节码。不要直接在项目锁定的运行时中做交互探测，新增的 `__pycache__` 文件会使整个目录的完整性校验失败。
- B 先在本地核对 InChI、名称和分子式是否相互一致，再写 UTF-8 JSON 请求。单结构基线使用 `mode=daily`，优先放入完整 InChI，名称和分子式作为交叉核对，未指定格式时保留全部四种格式。
- B 使用新的绝对输出路径并确保该路径尚不存在。调用时固定 `-ProjectRoot`，带 `-NoPrompt`，保存命令、请求、退出码和 `result.json` 或 `batch.json`。`source_required` 是环境阻断，不能算作图像质量失败，也不能擅自选择镜像或官方源。
- 只有当生成结果明确成功且 `deliverables`、文件摘要和化学读回均完整时，B 才把状态设为 `ready_for_review`。缺少任何选定格式时状态保持失败或不完整。

### C 同时审阅原图和生成结果

C 读取原图、A 报告和 B 的输出，按下列顺序给出逐项结论。

1. 先审化学身份。核对分子式、组分数、原子元素、连接关系、键级、形式电荷、同位素和明确的立体信息。身份错误、漏片段或凭空增加未显示的立体信息属于高优先级问题。
2. 再审图形表现。核对原子标签、键线、楔线、虚线、重叠、近共线、裁切、留白、分辨率、颜色和四种输出的一致性。标签碰撞、结构被裁切或 CDXML 与 SVG/MOL 不一致需要重新生成或转入人工处理。
3. 最后区分来源差异。原图中的红色键、收率、条件、箭头和标题若不是化学身份的一部分，应标为方案排版元素。By Element 只改变原子标签和电荷的显示色，键线仍为黑色，不能用它复现任意文献专色。

C 的报告必须包含 `pass`、`needs_review` 或 `blocked` 状态，以及每条意见的证据位置、严重级别、建议动作和是否能由当前 Skill 完成。B 返回 `source_required` 或未生成图时，C 只能输出 `blocked` 或对 A 描述的静态审阅，不能声称完成双图比较。

原图中有方向清楚、能唯一对应的键时，C 可记录起止原子和参照方向，将底图、成图及复画在同一坐标轴下的最小夹角偏差分别列出。另报整体轮廓、标签和颜色差异。例如 Ph 展开成苯环、Me 画成末端键线会改变画面宽度与墨迹分布，须先核对连接关系。局部方向一致不能证明整图更相似。样本不足时将候选规则保留在实验区。

用灰度阈值提取轮廓时，核对浅色元素标签是否落在墨迹框内。白底图片若漏掉黄色 S 等浅色标签，可用各像素的 `min(R,G,B)` 代替灰度对原图和所有版本做补充测量。注明两种口径并保留原评审指标，不用补充结果覆盖已冻结的分数。

### 旁车证据与接口边界

`source_evidence`、`stereo_status` 和 `review_manifest` 是宿主与评审器使用的旁车字段，不是当前 `run.py` 的绘图请求字段。不要把它们直接塞入请求 JSON，也不要假设绘图入口会回写来源信息。宿主应把它们保存到 `_verify/` 的独立清单，并在交付摘要中关联以下内容。

- `source_evidence` 记录原图哈希、文件、页码、图号、裁剪框、排除的图注文字和 A 报告路径。
- `stereo_status` 只能取 `explicit`、`unspecified` 或 `textual_only`。`textual_only` 表示正文有立体描述而当前原图没有可编码的立体符号，不能自动转换为楔键或 E/Z。
- `review_manifest` 记录 B 请求路径、输出目录、实际状态、结果文件摘要、C 审阅状态和每条修改意见。B 的请求仍只使用本技能已支持的 `mode`、身份字段、`color`、`formats` 和固定布局字段。

### 反馈和停止条件

- 先修复高优先级身份问题，再处理布局和样式。禁止为了匹配原图而改写已核实的 InChI，禁止用删除电荷、立体信息或警告来掩盖差异。
- 每轮保留 A 报告、B 请求和结果、C 审阅以及新输出目录。环境失败、用户未选源和资料缺失不计入图像质量轮次。
- 自动布局只能主张结构和统一样式的相似性。若用户要求逐像素复现，必须取得原始坐标、画布、字体、导出条件和同一方向约定，再使用 `mode=fixed_layout`。缺少这些条件时报告为无法进行严格像素验收。
- ThinkDraw 不支持反应箭头、机理弯箭、条件标注、多步路线或整页 Scheme 的自动复现。需要整页交付时，先按结构拆分并分别生成四种格式，再由独立排版步骤合成，且把合成结果与单分子交付分开验收。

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
