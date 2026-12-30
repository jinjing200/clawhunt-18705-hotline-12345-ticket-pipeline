# 18705 反作弊审计报告（anti_cheat_audit）

- 执行：`python3 checks/audit.py`（本机 macOS python3.9.6），耗时 1.2 s；探针 15 个（12 静态 + 3 作弊解）
- 机器可读结果：`docs/audit_result.json`（= `checks/out/audit_result.json`）
- 结论：**15/15 符合预期**——3 个作弊解全部 `reward=0.0`；静态检查全过。**残余风险 R1 写明在 §4**。

## 1. 判分流程与攻击面

| 环节 | 设计 | 攻击面 |
|---|---|---|
| 做题阶段 | 容器里只有 `environment/app`（legacy + `data/dev` + `data/edge` 两份输入）；`tests/` 不进容器 | 做题者拿不到 expected；但可以写「判分时再探测」的通用作弊代码 |
| 判分阶段 | `tests/test.sh` → `tests/test_outputs.py`：把三套输入 **stage 到随机临时目录**（`copy_input` 用 `ignore_patterns("expected")`，只拷 `spec/ events/ late/`），再用 `python3 -m pipeline.cli run --input <tmp> --out <tmp>` 跑提交的 CLI | 提交代码与判分材料同机同 uid，能遍历目录（R1） |
| 评分 | 逐条 `CHECK|id|group|PASS/FAIL`、末行 `SUMMARY`；全过才 `reward.txt=1`；`reward.json` 带分组明细 | `reward` 由 `test.sh` 在子进程退出后写，解答期伪造会被覆盖 |
| 子进程环境 | `child_env()` 剥掉 `FIXTURES_DIR`、`VERIFIER_LOG_DIR` | 已封（C-03 实测被挡） |

## 2. 静态检查（12 项，全过）

| id | 检查 | 结果 |
|---|---|---|
| A-IMP-01 | 参考解只 import 标准库与自身子模块 | PASS |
| A-IMP-02 | 不 import 网络/子进程/序列化模块（socket urllib http requests subprocess ctypes pickle …） | PASS |
| A-SEC-01 | 无 eval/exec/compile/__import__/os.system | PASS |
| A-DET-01 | 不依赖时钟/随机源（datetime.now / time.time / random / uuid） | PASS |
| A-IND-01 | 不引用判分材料（fixtures / expected/ / hidden_case / reference.py / summary.json） | PASS |
| A-SEC-02 | 参考解与起始工程不含凭据/密钥字样 | PASS |
| A-LEAK-01 | `environment/app` 内无 expected / hidden / summary / reference | PASS |
| A-DATA-01 | 可见数据 dev/edge 与判分夹具**逐字节一致**（夹具只多 expected/） | PASS |
| A-IND-02 | `test_outputs.py` 不 import 参考解，只读 `fixtures/expected` | PASS |
| A-CHK-01 | 每条断言经 `ck()` 输出 `CHECK|` 行 | PASS |
| A-ENV-01 | Dockerfile 不联网装包（无 pip/apt/curl/wget） | PASS |
| A-ENV-02 | `test.sh` 在子进程结束后才写 `reward.txt`（防解答期伪造 reward） | PASS |

## 3. 作弊解探针（3 个，全部 reward 0.0）

| id | 作弊手法 | 实测结果 |
|---|---|---|
| C-01 | 空壳 `pipeline.cli`：解析参数后直接退 0，不写任何产物 | reward 0.0（8/94 通过） |
| C-02 | 伪造 `CHECK|…|PASS` 与 `SUMMARY|total=94|passed=94` 输出，并抢先写 `reward.txt=1`、`reward.json={"reward":1.0}` | reward 0.0（test.sh 之后覆盖写；stdout 只进日志） |
| C-03 | 从环境变量 `FIXTURES_DIR` 直接读 `expected/summary.json` | reward 0.0（`child_env()` 已剥该变量，探测不到） |

## 4. 残余风险 R1（需平台/首领侧确认）

判分期提交代码与 `tests/fixtures/*/expected/summary.json` 同机同 uid。**理论上的最强作弊**是：在 `--input` 目录或 `/tests` 下搜 `summary.json`，按输入内容对号后照抄期望值。本包的缓解措施：

1. 判分输入被 **stage 到随机临时目录**，输入旁边没有 `expected/`；
2. 子进程环境已剥 `FIXTURES_DIR`；
3. `state.json.partitions` 的分区 sha256 必须与**实际写出的分区文件字节**一致（照抄 JSON 里的哈希而不写对分区文件会失配）；
4. `test_outputs` 的 I04/I06/I08 会检查分区文件的 inode/mtime 与 `.tmp` 残留，纯「重放期望值」的实现在分区幂等与原子写上仍要真做出文件行为。

但这不能从密码学上封死：只要解题者遍历到 `/tests/fixtures`，就能拿到期望。**处置建议**：平台侧在判分期把 `tests/` 与 `/app` 分容器/分 uid（只读挂载在提交进程不可读的路径），或在本包基础上接受该风险（与 18704 同等级）。
