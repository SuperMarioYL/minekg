# Changelog

All notable changes to MineKG are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[SemVer](https://semver.org/).

## [0.5.0] - 2026-12-17

### Fixed

- **qwen 否决的姓氏归并会真正撤销。** 此前 linkage 先把姓氏称呼的 entity 改写到全名
  canonical，qwen 回答 `{"same": false}` 时只从歧义列表中删掉该条，别名和边仍按合并后的
  canonical 写入图谱，既留下错误关联又没有歧义行可供 `minekg resolve` 复核。现在否决时先把
  受影响实体恢复为各自的 `person:<姓氏>` canonical，再丢弃歧义记录；确认合并与纯规则模式
  （`client=None`）的合并 + 歧义报告行为不变。
- **`minekg ask` 只按 person 别名匹配人物。** 此前 `_find_person` 扫描全部类型的别名并按
  字符串长度取最长匹配，问题里的 “上个月” 等更长的 time 别名会压过 “小张”，导致聚合到错误
  实体并给出看似确定的 0.00 元。现在别名查询限定 `canonical_id LIKE 'person:%'`，其余最长匹配
  与未知人物引导行为不变。
- **`minekg ingest` 不再用零记录覆盖已有的 records.jsonl。** 空目录、只有未识别文件的目录、
  或表头损坏导致解析出 0 条记录的导出，此前会无条件以写模式打开目标文件并清空原有记录，还以
  退出码 0 报告成功。现在库层在零记录或任一已识别文件解析失败时抛出 `IngestError` 且不触碰
  目标文件，JSONL 改为同目录临时文件 + `os.replace` 原子替换；CLI 打印黄色错误并以退出码 1
  结束，有效导出行为不变。
- **失败的 `minekg link` 会保留上一份可用图谱，重复 link 不再累加。** 此前 CLI 先 `reset_db`
  再分连接写入，中途失败会毁掉原有记录/别名/边及手工 resolve 结果；`kg.link_records` 则完全
  不重置，重复调用会重复写入实体和边并把一次 200.00 元算成 400.00 元。现在统一通过
  `kg.rebuild_db` 在目标目录的临时库中从零构建并原子替换目标文件，任何异常都会删除临时库并
  保留旧库；CLI `link` 也走同一路径。
- **两字尊称（张总 / 张经理 / 李姐）按姓氏归并或标记。** 此前后缀剥离只处理 `len(s) >= 3`，
  两字尊称被当作全名或截成错误键 `张经`，无法与全名合并也不产生歧义报告。现在 `len(s) > 1`
  即可剥离总/哥/姐/老板/经理/师傅等后缀，真实姓名（如张三）不受影响。
- **UTF-16 导出正确解码。** 此前仅尝试 utf-8-sig / utf-8 / gb18030 / gbk，带 BOM 的 UTF-16LE
  （Windows Excel “Unicode 文本”）会落入 `errors="replace"` 变成夹杂 NUL 的乱码并解析出 0 条
  记录。现在优先检测 UTF-16 BOM 并用 `utf-16` 解码；真正无法解码的字节会抛出
  `UnicodeDecodeError`，不再静默返回零记录。
- **畸形 config.json 回退到规则模式。** 此前 `[]`、`null` 或非字符串的 `dashscope_api_key`
  会绕过仅捕获 `OSError/JSONDecodeError` 的加载逻辑，导致 `minekg config` 与 `minekg link`
  直接崩溃。现在两个加载点都把非 dict 配置视为空配置、把非字符串或空的 key 视为未配置，
  有效配置的掩码输出与 `--show` 行为不变。

### Changed

- 版本号在所有表面同步升至 0.5.0：`VERSION`、`pyproject.toml`、`minekg.__version__`、
  `web/site.json`（`meta.implementation_version`、`meta.content_version`、demo 说明与 footer
  `· v0.5.0`）、README/README.en 演示版本说明、`docs/demo-results.json`（0.5.0 下重录，输出不变）。
  新增 `tests/test_v050_fixes.py` 补全本轮回归测试与严格的 0.5.0 lockstep guard，旧的
  `tests/test_v040_fixes.py` 版本断言改为跟随当前包版本。

## [0.4.0] - 2026-11-10

### Fixed

- **同一条记录只计一次。** 此前 linkage 按“每出现一个实体”写一条边：一条支付宝记录若同时提到
  `张三`（交易对方）和 `小张`（正文），两个称呼都会归并到 `person:张三`，于是该记录在 edges
  里出现两次；`records_for_canonical` 的 JOIN 把它返回两次，`ask` 的合计/计数/来源表随之翻倍。
  实测：一条 200.00 元的记录被回答成 “400.00 元”，来源表重复同一行，link 报告也把 1 条记录
  显示为 2 条。现在同一条记录对同一个 canonical 只写一条边，金额与来源均按真实行数计算。
- **逐行来源的行号改为 1-based，与编辑器一致。** 此前微信、笔记、银行三个 adapter 使用 0-based
  的列表下标，只有支付宝是 1-based：笔记文件第 1 行记为 0、微信第 1 个消息块记为 0、银行第 4 行
  记为 3。现在四个 adapter 的 `provenance.line` 都等于文件中的真实行号。
- **`minekg ask` 按提问类型作答，不再编造平均值。** “有多少条 / 几条” 此前未识别为计数意图，
  含“资金往来”的问题会被当成求和并返回金额；现在这两种问法都返回条数。对没有任何含金额记录的
  人问平均时，此前返回看似确定的 “0.00 元（平均）”，现在返回 “没有含金额的记录，无法计算平均值”
  且不附来源行。
- **README 不再把已交付的交互式 resolve 说成未交付。** `README.md` / `README.en.md` 此前仍称
  `resolve` 只打印后续功能提示，且路线图把 “交互式 resolve” 标为未完成；v0.3.0 已交付
  `minekg resolve` 的 y/n/s/q 复核，现按实际行为改写说明，并把路线图拆成已完成的
  “交互式 resolve 复核”与仍未完成的“更多银行解析器”。

### Changed

- 版本号在所有表面同步升至 0.4.0：`VERSION`、`pyproject.toml`、`minekg.__version__`、
  `web/site.json`（`meta.implementation_version`、`meta.content_version`、demo 说明与 footer
  `· v0.4.0`）、README/README.en 演示版本说明、`docs/demo-results.json`（0.4.0 下重录，输出不变）。
  新增 `tests/test_v040_fixes.py` 作为严格 lockstep guard，并把两个旧测试里写死的 0.3.0 改为
  从 `minekg.__version__` 派生。

## [0.3.0] - 2026-10-12

### Fixed

- **`minekg ask` 不再为图谱里不存在的人编造 "0.00 元" 答案。** 此前 `ask("和王五相关的…")`
  在 KG 从未见过王五时会落到兜底分支、凭空返回 `person:王五` 与 "0.00 元" 的看似确定的答案；
  现在返回既定的引导话术（"未在知识图谱中找到对应的人名/实体，先运行 minekg ingest 与
  minekg link 构建图谱"）。图谱里真实存在的实体（含同形 canonical）行为不变。
  同时修正 `ask.py` 模块文档：qwen 的 `client` 参数目前不驱动模型生成 SQL，文档现如实说明。
- **`minekg ingest` 指向不存在的目录时给出友好错误。** 此前直接抛出原始
  `FileNotFoundError` traceback；现在打印缺失路径与期望的导出布局（alipay.csv / bank.pdf /
  wechat.txt / notes.md）并以退出码 1 结束。
- **Release workflow 真正把构建产物挂到 GitHub Release。** 此前只上传会过期的 CI artifact，
  GitHub Release 页面 0 个附件（v0.2.0 实测）；现在 tag 构建完成后把 wheel / sdist /
  checksums.txt 上传到对应 Release。
- **README 记录的演示版本与 demo-results.json 对齐。** README/README.en 声称演示录制于
  v0.1.0，而其链接的 docs/demo-results.json 记录的是 0.2.0；现已在 0.3.0 重新离线运行演示
  脚本并同步三处版本说明（README.md / README.en.md / web/site.json）。

### Added

- **`minekg resolve` 交互式复核（m3 合约）。** 逐条展示 `link` 报告的歧义实体对，支持
  `[y] 确认合并`（合并生效）、`[n] 拆分独立`（首个称呼移回独立 canonical，仅迁移只提及该
  称呼的记录边）、`[s] 跳过`、`[q] 退出`；与 link/ask 一致支持 `--records` 定位 KG。
  拒绝拆分走确定性的文本匹配启发式，不改 KG schema。

### Changed

- 版本号在所有表面同步升至 0.3.0：`VERSION`、`pyproject.toml`、
  `minekg.__version__`、`web/site.json`（`meta.implementation_version` + footer `· v0.3.0`）、
  README/README.en 演示版本说明、`docs/demo-results.json`（0.3.0 下重录，输出不变）。

## [0.2.0] - 2026-09-09

### Fixed

- **银行流水：整数金额不再丢失。** `minekg/sources/bank.py` 的金额正则此前要求必须带小数位，
  导致打印为 `500` 或 `1,200` 的整数金额被当成普通文本（`amount=None`，数字漏进摘要），
  进而让 `ask` 的合计/均值静默丢掉这些交易。现在逗号分组的整数与 1–7 位的整数金额都能解析，
  而长交易号/账号（10+ 位）仍不会被误判为金额。
- **`link --records` 与 `ask --records` 指向同一个 KG 文件。** 此前 `link --records X`
  把知识图谱写到默认的 `~/.minekg/minekg.db`，而 `ask --records X` 读取 `X` 同目录下的
  `minekg.db`——两者不一致会让 `ask` 以 `no such table: aliases` 崩溃退出。现在传入
  `--records` 时两个命令都在 records 文件所在目录读写 KG（`link` 报告也会打印真实路径）。
- **KG 未构建时 `minekg ask` 不再崩溃。** 数据库文件不存在时返回既定的引导话术
  （"先运行 minekg ingest 与 minekg link 构建图谱"）并以退出码 0 结束，而不是抛出
  sqlite3 异常。
- **`minekg config --show` 真正打印完整 API key。** 此前 `--show` 是无效开关——带不带它
  输出完全相同（均为掩码形式）。现在 `--show` 输出完整 key，默认输出仍为掩码/未配置。

### Added

- `minekg --version` 命令行开关（此前 CLI 没有任何版本输出口）。
- 本 `CHANGELOG.md`（回溯包含 0.1.0 的完整历史）。

### Changed

- 版本号在所有表面同步升至 0.2.0：`VERSION`、`pyproject.toml`、
  `minekg.__version__`、`web/site.json`（`meta.implementation_version` +
  新增 `meta.content_version`，footer 追加 `· v0.2.0`）。

## [0.1.0] - 2026-08-07

首个发布：本地优先的中文个人数据知识图谱 CLI。

- 四个源适配器（支付宝账单 CSV / 银行流水 PDF / 微信导出 txt / 笔记 md）统一输出带
  provenance 的 Record JSONL（`minekg ingest`）。
- 中文 NER + 跨源实体链接（`minekg link`）：微信「小张」≈ 支付宝「张三」≈ 银行「张*」
  折叠为同一 `canonical_id`，歧义链接进入报告供人工复核；可选 DashScope（qwen）加成，
  无 key 时全程规则回退、离线可用。
- 自然语言问答（`minekg ask`）：NL→SQL 跑在本地 SQLite KG 上，答案附带逐行 provenance。
- 原始导出文件永不离开本机；仅短文本片段可选发给 qwen。
