# 展馆失物认领检索的模块与故障回归

- 领域：AI/ML - 搜索与推荐
- 展馆失物柜台根据混有展位俗称的失物登记单生成保留原文定位的认领候选卡。

## 功能模块

| 模块 | 操作 | 入口 | 核心文件 | 测试 |
| --- | --- | --- | --- | --- |
| M1 handover_book | 增量登记、发布、回滚并记录当前激活代际 | `POST /releases` | `src/hallclaim/handover_book/contracts.py`  `src/hallclaim/handover_book/service.py` | `tests/test_handover_book.py` |
| M2 alias_editor | 最长词典匹配保留字符跨度，候选按二元片段覆盖和近似短语排序 | `POST /find-claim` | `src/hallclaim/alias_editor/contracts.py` `src/hallclaim/alias_editor/rewrite.py` `src/hallclaim/alias_editor/service.py` | `tests/test_alias_editor.py` |
| M3 proof_strength | 按单调折线校准证明强度，将低样本量信号回缩至基准 | `POST /find-claim` | `src/hallclaim/proof_strength/contracts.py` `src/hallclaim/proof_strength/calibration.py` `src/hallclaim/proof_strength/service.py` | `tests/test_proof_strength.py` |
| M4 counter_visibility | 先验证区域、角色和所有者，再执行规则窗口内拒绝优先的裁决 | `POST /find-claim` | `src/hallclaim/counter_visibility/contracts.py` `src/hallclaim/counter_visibility/audience.py` `src/hallclaim/counter_visibility/service.py` | `tests/test_counter_visibility.py` |
| M5 claim_choices | 对候选实体去重并保留弱支持，低置信拒答、低分差转人工 | `POST /find-claim` | `src/hallclaim/claim_choices/contracts.py` `src/hallclaim/claim_choices/confidence_band.py` `src/hallclaim/claim_choices/service.py` | `tests/test_claim_choices.py` |
| M6 pickup_receipts | 记录决定与后续结果，按窗口查阅去重后的观测 | `GET /activity` | `src/hallclaim/pickup_receipts/contracts.py`  `src/hallclaim/pickup_receipts/service.py` | `tests/test_pickup_receipts.py` |
| M7 claim_protocol | 比较登记特征与失主提供的核验标记，并复核交接时限 | `POST /find-claim` | `src/hallclaim/claim_protocol/contracts.py` `src/hallclaim/claim_protocol/claim_protocol_rules.py` | `tests/test_claim_protocol.py` |

## 边界回归

| 编号 | 故障 | 处理位置 | 测试 |
| --- | --- | --- | --- |
| TRAP-23 | 闭区间会重复纳入已经到期的记录 | `src/hallclaim/counter_visibility/service.py` | `tests/test_counter_visibility.py::TestVisibility::test_explicit_end_is_exclusive` |
| TRAP-26 | 陈旧激活代际覆盖新变动 | `src/hallclaim/handover_book/service.py` | `tests/test_handover_book.py::TestCatalog::test_adjacent_versions_compare_epoch` |
| TRAP-41 | 进程重启不能丢失已发布代际 | `src/hallclaim/handover_book/service.py` | `tests/test_handover_book.py::TestCatalog::test_commit_and_restart` |
| TRAP-43 | 空查询无候选也有确定结果 | `src/hallclaim/alias_editor/service.py` | `tests/test_alias_editor.py::TestRetrieval::test_empty_request_distinct_from_dirty_row` |
| TRAP-44 | 高分证明样本必须经过折线校准及来源约束 | `src/hallclaim/proof_strength/service.py` | `tests/test_proof_strength.py::TestSignal::test_calibration_references_interpolation` |
| TRAP-45 | 混合全角与表情的别名仍能回切原文 | `src/hallclaim/alias_editor/service.py` | `tests/test_alias_editor.py::TestRetrieval::test_rewrite_offsets` |
| TRAP-53 | 加入其他候选不改变已存在候选的信号 | `src/hallclaim/proof_strength/service.py` | `tests/test_proof_strength.py::TestSignal::test_candidate_invariance_in_mixed_batch` |
| TRAP-54 | 修改字典后下游不复用上一份索引 | `src/hallclaim/alias_editor/service.py` | `tests/test_alias_editor.py::TestRetrieval::test_upstream_dictionary_replacement` |
| TRAP-61 | 错领率越界后未切通道、候选卡仍自动放行 | `src/hallclaim/proof_strength/calibration.py` `src/hallclaim/claim_choices/confidence_band.py` | `tests/test_channel_switch.py::TestChannelSwitchFlow::test_breach_then_guarded_then_recovery_uses_only_timely_receipts` |
| TRAP-62 | 权重压制误伤刚入库、佐证少却可靠的新物 | `src/hallclaim/proof_strength/calibration.py` | `tests/test_channel_switch.py::TestChannelSwitchFlow::test_newly_published_item_is_protected_after_switch` |
| TRAP-63 | 晚于查询时刻的回执/证明污染当次通道与校准 | `src/hallclaim/proof_strength/calibration.py` | `tests/test_channel_switch.py::TestChannelSwitchFlow::test_late_receipt_cannot_move_the_current_channel` |
| TRAP-64 | 未来、过期或未核验证明借新物保护混入自动放行 | `src/hallclaim/proof_strength/calibration.py` | `tests/test_channel_switch.py::TestGuardedWeights::test_future_proof_never_participates` |

发布安装同一个版本的索引、信号、限制与排序策略。服务以一次读取获得内容和实时限制，每张回执记录使用的版本与激活代际。
