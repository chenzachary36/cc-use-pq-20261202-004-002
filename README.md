# 赶集接访材料核验台

摊位先匿名登记咨询类别，居民之后用自己的已登记身份认领咨询。居民在本机计算材料摘要，并决定由哪位经办人、在何时之前核验哪一项材料。跨岗位经办人核验本人当前权限后只看到所分派的摘要。协调员查看材料进度，在必需项目全部核验后出具签章凭据。用途限于材料核验和进度证明，房屋审批、规划与选址另有线下流程。

## 启动和管理员操作

需要 Python 3.11 和 SQLite 3.35 以上版本。本项目只使用标准库，从项目根目录运行。

```sh
python3 -m unittest discover -s tests -v
python3 -m compileall -q marketdesk tests
python3 -m marketdesk demo
python3 -m marketdesk site-demo
python3 -m marketdesk initialize
python3 -m marketdesk create-key
python3 -m marketdesk serve
```

`demo` 同时跑既有三类核验/签章/补正流程和地点现场核验合成流程；`site-demo` 单独演示重建咨询的预约、一方先确认、旧证迟到、换版后重约和其他材料继续有效。演示使用合成登记，通过真实回环接口完成匿名认领、三类核验、签章、图纸补正和第二轮签章，并核对旧凭据。临时数据会随演示结束清理。服务默认只监听 `127.0.0.1:8071`。用 `--db` 与 `--key` 分别指定数据库和签章文件。服务信任本机管理员、系统时钟和独占文件，生产部署的实名审核和纸质原件核验由已获授权的现场流程承担。

管理员用 `import-registry` 导入权限为 `0600` 的 UTF-8 JSON。对象可含 `offices` 和 `people` 两组数组，每组至多 80 项。任何登记错误会使整份导入回滚。

| 登记项 | 字段 |
| --- | --- |
| 机构 | `code`、`name`、`area` |
| 人员 | `code`、`name`、`role`、初始 `password`，工作人员另含 `office` |

岗位含居民 `resident`、接访人员 `stall`、协调员 `coordinator`、审计员 `auditor`，四类核验员岗位分别为 `registrar`、`surveyor`、`design_reader`、`safety_reader`。每位核验员只能承担一个材料类别。居民不属于机构，只有同服务片区的核验机构和案件归属机构可形成授权。内部标识为 3 至 64 位小写字符，首位为英文字母。

用 `set-status` 停用或恢复登记人和机构，用 `reset-password` 在本机终端重置口令。停用时旧会话和受影响的待用披露权限会终止，重新启用后须重新登录和授权。已签结论仍可查证。`clean` 清理过期的登录失败记录和授权。`registry-report` 查看指定机构的账号与暂停影响，用 JSON 文件传入 `office`，人员报告另支持 `active_only`、`limit` 和 `after`。

## 居民终端

运行 `python3 -m marketdesk.terminal --help` 查看终端操作。每人以独占会话文件登录，口令由交互终端输入，不用命令行传递。登记成功后的作业可用 `call` 传递 JSON 文件或标准输入。

- 接访员使用 `print-card` 将认领卡写入新的独占文件。卡值不显示在标准输出。居民用 `claim-card` 认领。更正未认领咨询时可以带原卡使用 `replace-card`，原卡随即失效。
- `mark-material` 在本机读取材料并计算 SHA-256，服务器所需字段只有摘要。原件应由提交者或核验人按线下协议保管。
- `save-evidence` 将签章或审计片段保存到独占文件，可由登记方使用原签章配置执行 `verify` 或 `verify-export`。
- 结束终端操作可用 `logout`，还可重新核验口令或更改自己的口令。会话有效期一小时，关键操作要求本会话在最近四分钟内再次核验口令。

## 业务生命周期

咨询卡有效七天，须与已登录居民身份一起使用。认领转成正式核验申请，使用过的卡无法被其他居民再次认领。已认领后，原接访员的咨询清单仅显示类别和状态。应用不保存身份证号、家庭住址或材料原文。

材料类别包括住户 `household`、地点 `site`、图纸 `drawing` 和安全材料 `safety`。合成原址加层 `extension` 需要住户、图纸和安全材料，原址重建 `rebuild` 需要住户、地点和安全材料，另行选址 `relocation` 需要住户、地点和图纸。授权最长 48 小时。核验员只有打开有效授权后才能提交结论，不能代居民转交本人的范围。居民可在结论形成前撤回，核验员也可退回未完成授权。

居民替换一项材料后，只终止该项旧版本的待用权限。其他类别已有结论保持有效。形成签章后需先开始一轮补正，之前签过的凭据保留原内容并显示历史状态。协调员不能读取摘要，审计可以按本机构参与过的事实查看事件或核对签章片段。

## 地点材料现场核验

重建 `rebuild` 和另行选址 `relocation` 都含地点 `site` 材料；其中需要镇村联审上门踏勘的地点核验，可在既有摘要核验之外启用“约访 + 双方同场确认”。未启用约访的地点咨询仍走 `grant-review` → `open-review` → `enter-finding` 的原路径，历史咨询和其他类别完全不受影响。

- 居民对某一版当前地点摘要调用 `create-site-visit`，指定同服务片区的 `surveyor` 踏勘员，给出 `visit` 约访编号、约定现场时间 `scheduled_at`、核对截止 `expires`（不超过 48 小时）和同场核对口令 `phrase`。约访编号同时作为该版地点的授权编号（`permissions.code`），口令只以每约访随机盐的 scrypt 散列保存，任何响应和审计都不回显口令或散列。系统只保存材料 SHA-256 摘要、时间和确认事实，不记录地址、坐标或现场原件。
- 居民和被指定踏勘员分别在本人有效会话（关键写入仍要求最近四分钟内重新核验口令）中调用 `confirm-site-visit`，提交同一 `visit` 和同一 `phrase`。服务按会话身份判定确认方：踏勘员不能代替居民，居民也不能代替踏勘员；口令错误返回 `visit_phrase_mismatch`。未被指定的其他踏勘员、其他类别核验员和外片区人员对约访的读取或确认一律按 `not_found` 拒绝，`list-site-visits` 也只返回本人作为居民或被指定踏勘员的约访（协调员、审计员按案件机构可查）。
- 只有一方确认时约访保持 `open`，踏勘员提交 `enter-finding` 会被 `visit_confirmation_incomplete` 拒绝，不能据此出章。两方都在截止前确认后约访转为 `complete` 并记录 `completed_at`；此后踏勘员仍须先 `open-review` 查看与授权一致的摘要，再补交 `enter-finding`，前提是授权未过期、案件仍在收集且地点版本与摘要未变。结论写入后约访转为 `concluded` 并回挂 `finding` 序号，结论响应和审计事件带 `visit`。
- 居民 `revoke-site-visit` 或经 `revoke-review` 撤回、换版 `attach-material`、关闭案件、停用人员/机构、清理过期授权，都会在同一事务内终止关联授权并把约访置为 `voided`，同时保留已发生的各方确认时间，并写入排序结论 `outcome`：`completed_before_void` 表示双方齐备在先、旧版同次核对已完成；`voided_before_completion` 表示作废在先（例如第二方确认迟到，调用返回 `visit_voided`）。两种情况下旧约访都仍可用 `view-site-visit` / `list-site-visits` 查证，但旧授权已终止，旧凭据不能推进当前材料；换版后居民须对新版重新 `create-site-visit`（新编号、新口令）。
- 换版与最后一个确认在并发下由 `BEGIN IMMEDIATE` 写事务线性化：后提交的一方看到先提交的结果，排序结论与审计链序号一致，`tests/test_site_visit.py` 含屏障并发用例，两种交错都有确定性不变量。
- 协调员 `issue-certificate` 时，地点检查项会带上 `visit` 与 `visit_completed`；`integrity.inspect`（含 `inspect-archive` 副本复核）校验该约访确已双方确认、结论序号与签章引用一致且完成时间不晚于出证。没有约访的旧地点结论不带 `visit`，仍按原方式入证。协调员在 `coordinator-queue` 的地点类别上可看到 `site_visit` 双方确认进度。

终端日常入口仍统一用 `call` 传递 JSON 文件或标准输入（JSON 文件须为当前用户独占、不含组/其他权限，即 `chmod 600`；用 `-` 从标准输入读取则无文件权限要求），例如：

```sh
# 预约（正文也可写入 0600 的 appoint.json 后把路径作为第三个参数）
python3 -m marketdesk.terminal --session resident.session call create-site-visit req-appoint - <<'JSON'
{"case":"consult-demo","version":3,"reviewer":"site-reviewer","visit":"visit-site-1",
 "scheduled_at":1800000000,"expires":1800003600,"phrase":"<线下约定的同场口令>"}
JSON

# 居民与踏勘员各自在本人会话中用同一约访编号和口令确认
python3 -m marketdesk.terminal --session resident.session call confirm-site-visit req-resident-confirm - <<'JSON'
{"visit":"visit-site-1","phrase":"<线下约定的同场口令>"}
JSON
python3 -m marketdesk.terminal --session surveyor.session call confirm-site-visit req-surveyor-confirm - <<'JSON'
{"visit":"visit-site-1","phrase":"<线下约定的同场口令>"}
JSON

# 地点核验结论仍走既有 enter-finding（约访双方齐备是地点类的额外前提）
python3 -m marketdesk.terminal --session surveyor.session call enter-finding req-site-finding finding.json

# 凭据查询
python3 -m marketdesk.terminal --session resident.session call view-site-visit req-view-visit - <<'JSON'
{"visit":"visit-site-1"}
JSON
python3 -m marketdesk.terminal --session resident.session call list-site-visits req-list-visits - <<'JSON'
{"case":"consult-demo"}
JSON
```

## 接口约定

本机回环 API 接收 UTF-8 JSON。POST `/v1/session` 提交 `code` 和 `password`，后续在 Bearer 请求头中带会话凭据。POST `/v1/recheck` 接收 `password`，POST `/v1/change-password` 接收 `previous` 和 `new`。所有日常办理统一 POST `/v1/call`，顶层含 `action`、`request` 和 `body`。成功在 `data` 中返回，失败在 `error` 中返回稳定代码和值。已生效的写入可由同一身份使用原请求编号及原内容取得原结果。授权打开等敏感读取会重新验证当前权限，历史成功结果不重新授予敏感读取权。所有时间为 UTC Unix 秒，期限采用左闭右开区间。

| 业务操作 | 正文字段 |
| --- | --- |
| `record-consultation` | `code`、`topic` |
| `revise-consultation` | `consultation`、`topic`、`previous_card` |
| `view-consultation`、`discard-consultation` | `consultation` |
| `list-consultations` | 可选 `state`、`after`、`limit` |
| `claim-consultation` | `consultation`、`claim_card` |
| `attach-material` | `case`、`version`、`category`、`digest` |
| `grant-review` | `case`、`version`、`category`、`reviewer`、`permission`、`expires` |
| `revoke-review`、`open-review` | `permission` |
| `return-review` | `permission`、`reason`，原因可选 `temporary_absence`、`conflict_declared`、`incorrect_routing` |
| `enter-finding` | `permission`、`digest`、`result`、`reason`；地点授权若关联约访，须约访双方已确认并自动回挂 `visit` |
| `create-site-visit` | `case`、`version`、`reviewer`、`visit`、`scheduled_at`、`expires`、`phrase`；`visit` 同时作为地点授权编号 |
| `confirm-site-visit` | `visit`、`phrase`；居民或被指定踏勘员按会话身份分别确认，可幂等重试 |
| `view-site-visit` | `visit`；居民、被指定踏勘员、案件机构协调员/审计可查，其他人按 `not_found` 拒绝 |
| `list-site-visits` | 可选 `case`、`state`（`open`/`complete`/`concluded`/`voided`）、`after`、`limit` |
| `revoke-site-visit` | `visit`；居民撤回约访并终止关联授权，保留确认事实与排序结论 |
| `close-case`、`reopen-case` | `case`、`version` |
| `issue-certificate` | `case`、`version`、`certificate` |
| `view-certificate` | `certificate` |
| `view-case` | `case` |
| `case-timeline` | `case`，可选 `kind`、`category`、`after`、`limit` |
| `compare-cycles` | `case`、`from_cycle`、`to_cycle` |
| `list-cases`、`coordinator-queue` | 可选 `after`、`limit` 及所需状态筛选 |
| `list-permissions`、`list-findings`、`list-certificates`、`reviews-due` | 按相关办理体及游标分页，其中核验到期列表用可选 `seconds` |
| `staff-list`、`view-audit`、`export-audit` | 名册使用 `office`，审计使用分页字段，导出使用 `start`、`end` 及可选 `case` |
| `whoami`、`signout`、`sessions`、`retire-session` | 会话列表允许 `limit`，停用另一会话使用 `session` |

核验通过用 `verified` 和 `source_confirmed`，需补正用 `needs_correction` 并附 `document_unreadable`、`identifier_disagrees` 或 `signature_absent`。等待清单对本机构的待办理申请按游标查询，可选 `status` 和 `overdue`。它不包含居民的材料摘要。`reviews-due` 只返回本人有权处理且即将到期的授权。

## 离线复核

`inspect` 校验审计链、材料序列、授权事实、地点约访的双方确认与排序结论，以及签过的凭据引用（含地点检查项与同次约访的对应）。`archive` 将活动数据复制到一个新的独占 SQLite 文件，校验通过才公开副本路径。`inspect-archive` 用原签章配置复核副本，不把副本当活动服务。审计导出受本机构权限和所选开始、结束时间限制，最长 31 天，每份最多 180 项，可用 `verify-export` 对照仍持有的审计记录。签章密钥只由登记方保管。
