<!-- --- project-initializer (managed) START --- -->
# 项目协作规范

## 一、目录约定（强制）

- 所有测试、验证与验收脚本必须放在项目根目录的 `_verify/` 下，且不纳入任何 Git 仓库
- 所有项目 agent 文档必须放在 `project-docs/` 下：
  - `goal.md`：目标文档
  - `project-plan.md`：构建计划书
  - `buildlog.md`：构建/修复日志
  - `teach.md`：项目讲解笔记
  - `clear-up.md`：清理分析与执行报告
- 其它项目文件（各类分析、验收报告、调研资料等）必须放在 `project-docs/docs/` 下
- 各类参考文件（外部项目源码、示例、素材、调研资料等）必须放在项目根目录的 `reference-projects/` 下，且不纳入任何 Git 仓库
- 项目源代码与配置放在项目根目录或其业务子目录中，不得写入 `project-docs/`、`_verify/` 或 `reference-projects/`

## 二、仓库布局

- **主仓库**（项目根目录）：只追踪源代码、配置、`.gitignore` 与 `AGENTS.md`；通过 `.gitignore` 排除 `project-docs/`、`_verify/` 与 `reference-projects/`
- **project-docs 仓库**（`project-docs/`）：与主项目不同的独立 Git 仓库，负责所有文档（含 `docs/` 子目录），不得仅用主仓库的其他分支保存文档
- **GitHub 默认设置**：主体仓库 `<项目主体名称>` 为 `public`；文档仓库 `<项目主体名称>-docs` 为 `private`。本项目默认使用 `ThinkDraw`（公开）与 `ThinkDraw-docs`（私有），本地文档目录保持 `project-docs/`
- **远程隔离**：两个本地仓库分别绑定不同的 GitHub 仓库，推送前核对实际 owner、仓库名与推送 URL（含 `pushurl`），禁止将文档推送至主体仓库
- **隐私保护**：仅在用户明确要求公开文档仓库时才允许改变文档库私有默认值；已有私有主体库不自动转公开。公开上传前确认主仓库当前跟踪内容及待推送历史均不含 `project-docs/` 文档；没有公开文档授权且无法验证文档库为 `PRIVATE` 时，停止远程发布

## 三、任务范围与编号（强制）

- 正式任务编号固定为 `A-1-001`：单个大写字母代表不同任务范围；阶段在每个范围内从 `1` 开始；具体步骤在每个阶段内从 `001` 开始、固定三位，不使用 `000`
- `project-creator-cn` 必须在 `goal.md` 中明确本次是否有必要新增任务范围、理由、边界与复用或新增的字母；例如使用项目处理文档与对项目进行二次改造属于不同任务范围
- `project-planner-cn` 在 `project-plan.md` 中登记范围和阶段、分配完整任务编号；其他 agents 引用已有编号，不自行新开号，不因修复、讲解或清理就另开范围
- 计划按范围字母、阶段数值、步骤数值排序，执行时先满足依赖；日志、验证、提交说明与交接使用同一完整编号。既有编号不重排或复用，旧流水号按 planner 给出的映射追溯
- 尚未编排的初始化、澄清、独立讲解/清理/排查写明「关联任务：无（尚未编排）」；`Sxxx`、`QA-Sxxx-Qxxx` 与风险条目号保留为辅助追溯编号，不替代正式任务编号
- 各 agent 只写入其职责内文件：creator → `goal.md`，planner → `project-plan.md`，builder / bugfix → `buildlog.md`，explainer → `teach.md` 与获准的 `docs/` 架构图，cleanup → `clear-up.md`；初始化阶段只创建索引与占位文件，不预写其他 agent 文档

## 四、提交约定（强制）

每完成一次任务必须分别检查两个仓库，并按本次实际变更提交；两库都有变更时产生 **2 个 Git 提交**：

1. **主项目仓库提交**：只包含本任务涉及的源码/配置，不包含 `project-docs/`、`_verify/` 与 `reference-projects/`
2. **project-docs 独立仓库提交**：只包含本任务在当前 agent 文件白名单内产生的文档

纯文档任务只提交文档库；无变更的仓库如实说明，不制造空提交，不把旧 HEAD 当作本次提交。有关联正式任务时，两个提交说明均引用同一完整任务编号。下列命令只在对应仓库有本次变更时执行：

```powershell
# 1) 主仓库
git status --short
git add <本任务涉及的文件路径>
git commit -m "<type>: <描述>"

# 2) project-docs 仓库
git -C project-docs status --short
git -C project-docs add <本次涉及的文档路径>
git -C project-docs commit -m "docs: <描述>"
```

- 两个仓库均**禁止**使用 `git add .` 或 `git add -A`，必须显式列出路径
- 禁止把 `_verify/`、`reference-projects/` 下的文件、`.env`、密钥文件提交到任何仓库
- 本次实际变更仓库尚未成功提交时，不得宣告完成
<!-- --- project-initializer (managed) END --- -->
