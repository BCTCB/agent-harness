# Agent Harness 测试与交付报告

- 项目路径：`/Users/wenxiaozhu/Desktop/实习项目/agent-harness`
- Python：`3.13.1`；虚拟环境：`.venv`。
- 发行包：`agent-harness`；实际导入路径：`/Users/wenxiaozhu/Desktop/实习项目/agent-harness/src/agent_harness/__init__.py`。
- 普通导入及从项目外工作目录执行的 `python -I` 隔离导入均指向新项目；旧导入名和旧发行包已从新虚拟环境移除。
- 只读参考的 33 个源码、测试、夹具及配置文件 SHA-256 与任务开始前一致。所有修改和运行文件都在新项目中。

## 三批测试结果

每批均先完成相关测试，再执行 `python -m unittest discover -s tests -q`。

| 批次 | 相关测试 | 完整离线回归 | 完整回归耗时 | 日志 |
| --- | ---: | ---: | ---: | --- |
| 1 | 29 通过 | 146 通过 | 0.726 秒 | [相关](.verification/batch1-related.log) · [完整](.verification/batch1-full.log) |
| 2 | 107 通过 | 157 通过 | 0.808 秒 | [相关](.verification/batch2-related.log) · [完整](.verification/batch2-full.log) |
| 3 | 96 通过 | 168 通过 | 1.147 秒 | [相关](.verification/batch3-related.log) · [完整](.verification/batch3-full.log) |

- 最终保留基线 139 项测试，新增 29 项，共 168 项，失败 0、错误 0、跳过 0。
- `python -m pip check`：`No broken requirements found.`
- `LANGFUSE_TRACING_ENABLED=false python -I examples/offline_demo.py`：通过。使用一个 `prepare_note` 工具类型，两次执行、两次输出审核；生成阶段剩余预算依次为 `[2, 1, 1, 0]`。只交付第二次审核通过的 `Shipment follow-up` 草稿。
- [模拟结果](.verification/offline-demo.json) · [安装日志](.verification/batch3-install.log) · [依赖快照](.verification/dependencies.txt) · [最终机器可读记录](.verification/result.json)。
- 测试替身和模拟传输验证流程与边界；不表示已验证真实模型的业务判断质量。本次未进行在线模型评测。

## 模块改动

| 模块 | 改动与保留行为 |
| --- | --- |
| `config.py`（新增） | 调用方提示词、分类顺序/拒绝规则、意图词汇、备用回复、工具禁用与意图条件。 |
| `models.py` | 保留严格决策和受限状态约束；分类及原因码通用化，以 `intents` 和显式 `escalation_recommended` 代替健身目标与医疗语义。 |
| `dialogue.py`、`reviewer.py` | 使用调用方规则；审核分阶段并校验词汇；工具意图条件来自配置。 |
| `pipeline.py` | 保留输入审核→生成/工具→输出审核→最多一次修订；固定备用回复；结构化字典复制给输出审核，审核通过后才进入结果。 |
| `answers.py`（新增） | 统一回答类型及空文本、主机处理器、工具来源、提取路径和预览规则；只接受本次尝试的成功工具结果。 |
| `react.py`、`react_schema.py`、`answer_stream.py` | schema、最终解析、流预览共用 AnswerTypes；保留权限、失败预算、修订剩余预算、期限与上下文隔离。 |
| `runtime.py`、`__init__.py` | 向生成与审核传递同一配置；公开通用接口；统一新导入名。 |
| `pyproject.toml`、`README.md`、`examples/offline_demo.py` | 新发行包、独立安装、通用工具用法和完整离线验收示例。 |

以下模块仅移动到新包，内容与只读参考相同：`deepseek.py`, `draft_stream.py`, `errors.py`, `gemini.py`, `llm.py`, `observability.py`, `progress.py`, `providers.py`, `tool_registry.py`, `tools.py`。

## 测试迁移说明

- 所有原有测试保留，并按通用业务语义调整名称或夹具。分类 `ok/limited/blocked` 为默认调用方配置；原本由健身分类隐式触发的拒绝/求助语义改为调用方规则和显式升级标记，并增加配置边界测试。
- 输入阶段不再接受 clarify/revise；输出阶段的澄清与一次修订仍覆盖。旧测试中模拟审核器的输入澄清路径，改为验证拒绝路径，并新增对模拟审核器非法输入决策的拒绝断言。
- 账单总价、数量回显、double、标签读取，以及账户/工单/手册查询替代健身工具；原有严格类型、权限、预算、序列化和隔离断言保留。
- 旧固定个人数据类型改为测试夹具显式配置的 `records`；空模型文本只有主机处理器生成非空文本后才能交给输出审核。
- 输入审核夹具改为通用服务请求，离线模拟用例检查配置与路由传递，不把模拟结果表述为真实模型识别能力。

## 每项测试当前验证的行为

下列清单覆盖所有修改过的测试和新增验收。方法名保留英文便于定位；“基线保留/通用化”对应原有 139 项。

### test_acceptance.py

新发行包/隔离导入、独立离线示例、双供应商配置、禁用先于验证、意图不越权、取消清理、修订剩余预算和结构化证据并发隔离。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `HarnessAcceptanceTests.test_installed_distribution_and_isolated_import_use_only_the_new_package` | Installed distribution and isolated import use only the new package. | 新增 |
| `HarnessAcceptanceTests.test_offline_demo_uses_one_generic_tool_type_and_delivers_only_the_reviewed_revision` | Offline demo uses one generic tool type and delivers only the reviewed revision. | 新增 |
| `HarnessAcceptanceTests.test_public_runtime_propagates_custom_answer_and_review_config_to_both_providers` | Public runtime propagates custom answer and review config to both providers. | 新增 |
| `HarnessAcceptanceTests.test_disabled_tools_cannot_even_run_parameter_validators` | Disabled tools cannot even run parameter validators. | 新增 |
| `HarnessAcceptanceTests.test_caller_intent_never_grants_registry_authorization` | Caller intent never grants registry authorization. | 新增 |
| `HarnessAcceptanceTests.test_cancellation_during_structured_output_review_retracts_and_cleans_the_turn` | Cancellation during structured output review retracts and cleans the turn. | 新增 |
| `HarnessAcceptanceTests.test_exhausted_structured_revision_never_delivers_either_proposal` | Exhausted structured revision never delivers either proposal. | 新增 |
| `HarnessAcceptanceTests.test_revision_can_use_only_the_unspent_portion_of_the_same_tool_budget` | Revision can use only the unspent portion of the same tool budget. | 新增 |
| `HarnessAcceptanceTests.test_concurrent_structured_turns_and_later_request_never_share_tool_evidence` | Concurrent structured turns and later request never share tool evidence. | 新增 |
| `HarnessAcceptanceTests.test_structured_source_path_must_exist_and_resolve_to_an_object` | Structured source path must exist and resolve to an object. | 新增 |
| `HarnessAcceptanceTests.test_streaming_structured_type_never_exposes_model_prose_or_tool_payload` | Streaming structured type never exposes model prose or tool payload. | 新增 |

### test_agent_observability.py

两供应商的 span 层级与关联、工具失败、并发 trace 隔离、流关闭/取消及可观测性失败不影响业务。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `TraceTests.test_deepseek_workflow_uses_existing_trace_hierarchy_and_correlation` | Deepseek workflow uses existing trace hierarchy and correlation. | 基线保留/通用化 |
| `TraceTests.test_deepseek_cancelled_stream_keeps_partial_trace_and_closes_upstream` | Deepseek cancelled stream keeps partial trace and closes upstream. | 基线保留/通用化 |
| `TraceTests.test_full_agent_trace_includes_tools_reviews_generations_and_revision` | Full agent trace includes tools reviews generations and revision. | 基线保留/通用化 |
| `TraceTests.test_tool_result_failures_are_errors_even_without_an_exception` | Tool result failures are errors even without an exception. | 基线保留/通用化 |
| `TraceTests.test_concurrent_tasks_keep_distinct_trace_and_session_context` | Concurrent tasks keep distinct trace and session context. | 基线保留/通用化 |
| `TraceTests.test_stream_is_open_until_consumed_and_records_complete_output` | Stream is open until consumed and records complete output. | 基线保留/通用化 |
| `TraceTests.test_cancelled_stream_ends_and_keeps_partial_output` | Cancelled stream ends and keeps partial output. | 基线保留/通用化 |
| `TraceTests.test_decoder_failure_closes_stream_and_restores_parent_context` | Decoder failure closes stream and restores parent context. | 基线保留/通用化 |
| `TracingFailureTests.test_missing_credentials_and_explicit_disable_do_not_initialize_sdk` | Missing credentials and explicit disable do not initialize sdk. | 基线保留/通用化 |
| `TracingFailureTests.test_initialization_failure_is_logged_once_and_does_not_stop_work` | Initialization failure is logged once and does not stop work. | 基线保留/通用化 |
| `TracingFailureTests.test_update_and_exit_failures_preserve_original_business_error` | Update and exit failures preserve original business error. | 基线保留/通用化 |
| `TracingFailureTests.test_start_failure_does_not_skip_business_work` | Start failure does not skip business work. | 基线保留/通用化 |

### test_agents.py

输入/输出双审核、固定拒绝、风险聚合、一次修订、错误与完整工作流期限；Gemini 传输与安装边界。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `AgentPipelineTests.test_normal_answer_requires_input_and_output_approval` | Normal answer requires input and output approval. | 基线保留/通用化 |
| `AgentPipelineTests.test_blocked_input_skips_dialogue_and_returns_fixed_reply` | 调用方配置为拒绝的输入不生成、不执行工具，返回固定备用回复；升级标记由审核显式提供。 | 基线保留/通用化 |
| `AgentPipelineTests.test_unsafe_output_is_never_published` | Unsafe output is never published. | 基线保留/通用化 |
| `AgentPipelineTests.test_revision_keeps_constraints_and_never_downgrades_assessment` | Revision keeps constraints and never downgrades assessment. | 基线保留/通用化 |
| `AgentPipelineTests.test_revision_is_bounded_and_falls_back` | Revision is bounded and falls back. | 基线保留/通用化 |
| `AgentPipelineTests.test_input_refusal_skips_dialogue` | 输入拒绝阻止生成；输入 clarify/revise 被配置边界测试拒绝，输出 clarify 仍由独立用例覆盖。 | 基线保留/通用化 |
| `AgentPipelineTests.test_review_failure_propagates_without_publishing_draft` | Review failure propagates without publishing draft. | 基线保留/通用化 |
| `AgentPipelineTests.test_review_schema_rejects_invalid_or_inconsistent_decisions` | 无效 JSON、输入 revise、allow/restricted 或 refuse/restricted 不一致、额外持久化字段均被拒绝；分类语义由配置测试覆盖。 | 基线保留/通用化 |
| `GeminiTransportTests.test_blank_configuration_does_not_call_network` | Blank configuration does not call network. | 基线保留/通用化 |
| `GeminiTransportTests.test_system_instruction_and_structured_review_are_separate_from_user_data` | System instruction and structured review are separate from user data. | 基线保留/通用化 |
| `GeminiTransportTests.test_status_codes_and_timeouts_are_sanitized` | Status codes and timeouts are sanitized. | 基线保留/通用化 |
| `GeminiTransportTests.test_blocked_truncated_empty_or_malformed_responses_fail_closed` | Blocked truncated empty or malformed responses fail closed. | 基线保留/通用化 |
| `PublicRuntimeTests.test_public_runtime_completes_reviews_and_closes_provider` | Public runtime completes reviews and closes provider. | 基线保留/通用化 |
| `PublicRuntimeTests.test_public_runtime_rejects_missing_configuration_before_provider_call` | Public runtime rejects missing configuration before provider call. | 基线保留/通用化 |
| `PublicRuntimeTests.test_complete_workflow_deadline_cancels_provider_and_reports_unavailable` | Complete workflow deadline cancels provider and reports unavailable. | 基线保留/通用化 |
| `PublicRuntimeTests.test_installed_package_imports_without_backend_or_framework_dependencies` | Installed package imports without backend or framework dependencies. | 基线保留/通用化 |

### test_answer_types.py

统一回答词汇、schema/解析/预览一致性、结构化输出审核后交付、成功且当前尝试的工具来源、禁用/意图限制及渲染要求。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `AnswerTypeTests.test_structured_payload_is_reviewed_before_delivery_and_never_previewed` | Structured payload is reviewed before delivery and never previewed. | 新增 |
| `AnswerTypeTests.test_rejected_structured_payload_is_omitted_and_preview_is_retracted` | Rejected structured payload is omitted and preview is retracted. | 新增 |
| `AnswerTypeTests.test_structured_revision_requires_a_fresh_tool_result_and_uses_remaining_budget` | Structured revision requires a fresh tool result and uses remaining budget. | 新增 |
| `AnswerTypeTests.test_failed_or_absent_tool_results_cannot_be_delivered_as_structure` | Failed or absent tool results cannot be delivered as structure. | 新增 |
| `AnswerTypeTests.test_disabled_tools_are_hidden_and_forged_calls_never_execute` | Disabled tools are hidden and forged calls never execute. | 新增 |
| `AnswerTypeTests.test_intent_gates_are_caller_defined_and_do_not_override_registry_permissions` | Intent gates are caller defined and do not override registry permissions. | 新增 |
| `AnswerTypeTests.test_custom_preview_policy_applies_to_streaming_and_nonstreaming_paths` | Custom preview policy applies to streaming and nonstreaming paths. | 新增 |
| `AnswerTypeTests.test_processed_preview_never_emits_model_prose_and_missing_processor_fails` | Processed preview never emits model prose and missing processor fails. | 新增 |
| `AnswerTypeTests.test_unknown_answer_kind_fails_in_parser_and_stream_decoder` | Unknown answer kind fails in parser and stream decoder. | 新增 |
| `AnswerTypeTests.test_schema_and_decoder_share_the_same_custom_answer_vocabulary` | Schema and decoder share the same custom answer vocabulary. | 新增 |
| `AnswerTypeTests.test_invalid_rendering_policy_and_mismatched_agent_config_are_rejected` | Invalid rendering policy and mismatched agent config are rejected. | 新增 |

### test_deepseek.py

供应商选择、凭据隔离、JSON 与 SSE 传输、Unicode/私有推理过滤、关闭与取消；通用查询工具完整流程和修订。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `ProviderSelectionTests.test_default_and_blank_provider_keep_existing_gemini_behavior` | Default and blank provider keep existing gemini behavior. | 基线保留/通用化 |
| `ProviderSelectionTests.test_deepseek_configuration_is_independent_of_inactive_gemini` | Deepseek configuration is independent of inactive gemini. | 基线保留/通用化 |
| `ProviderSelectionTests.test_unknown_provider_fails_and_explicit_settings_override_environment` | Unknown provider fails and explicit settings override environment. | 基线保留/通用化 |
| `ProviderSelectionTests.test_missing_selected_configuration_fails_before_network` | Missing selected configuration fails before network. | 基线保留/通用化 |
| `DeepSeekTransportTests.test_request_keeps_instructions_separate_and_uses_json_mode` | Request keeps instructions separate and uses json mode. | 基线保留/通用化 |
| `DeepSeekTransportTests.test_plain_text_generation_does_not_enable_json_mode` | Plain text generation does not enable json mode. | 基线保留/通用化 |
| `DeepSeekTransportTests.test_status_and_network_failures_are_sanitized` | Status and network failures are sanitized. | 基线保留/通用化 |
| `DeepSeekTransportTests.test_empty_truncated_blocked_or_malformed_responses_fail_closed` | Empty truncated blocked or malformed responses fail closed. | 基线保留/通用化 |
| `DeepSeekTransportTests.test_json_mode_rejects_invalid_objects_and_ambiguous_values` | Json mode rejects invalid objects and ambiguous values. | 基线保留/通用化 |
| `DeepSeekTransportTests.test_stream_supports_unicode_keepalives_usage_and_private_reasoning` | Stream supports unicode keepalives usage and private reasoning. | 基线保留/通用化 |
| `DeepSeekTransportTests.test_incomplete_malformed_or_failed_streams_never_complete` | Incomplete malformed or failed streams never complete. | 基线保留/通用化 |
| `DeepSeekTransportTests.test_cancellation_and_early_close_release_upstream` | Cancellation and early close release upstream. | 基线保留/通用化 |
| `DeepSeekWorkflowTests.test_runtime_executes_generic_lookup_tools_then_reviews_and_revises` | 通用账户/工单/手册查询工具在 DeepSeek 普通与流式路径均被执行；输出两次审核，修订不重复已完成的读取。 | 基线保留/通用化 |
| `DeepSeekWorkflowTests.test_input_refusal_and_invalid_review_never_generate_a_draft` | Input refusal and invalid review never generate a draft. | 基线保留/通用化 |

### test_draft_stream.py

Unicode/JSON/SSE 分片、路由确定前缓冲、工具和非模型预览文本隐藏、先显示后审核、修订/失败/取消时撤回与并发回调隔离。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `AnswerDecoderTests.test_every_possible_split_preserves_unicode_escapes_and_newlines` | Every possible split preserves unicode escapes and newlines. | 基线保留/通用化 |
| `AnswerDecoderTests.test_answer_first_waits_until_final_routing_metadata_is_known` | Answer first waits until final routing metadata is known. | 基线保留/通用化 |
| `AnswerDecoderTests.test_tool_arguments_and_records_model_prose_are_never_emitted` | Tool arguments and records model prose are never emitted. | 基线保留/通用化 |
| `AnswerDecoderTests.test_invalid_unicode_duplicate_keys_and_excessive_output_fail` | Invalid unicode duplicate keys and excessive output fail. | 基线保留/通用化 |
| `ProviderStreamTests.test_chunks_arrive_separately_and_thought_parts_stay_private` | Chunks arrive separately and thought parts stay private. | 基线保留/通用化 |
| `ProviderStreamTests.test_truncation_malformed_and_provider_block_never_complete` | Truncation malformed and provider block never complete. | 基线保留/通用化 |
| `DraftLifecycleTests.test_provider_stream_can_execute_tools_without_exposing_their_transport` | Provider stream can execute tools without exposing their transport. | 基线保留/通用化 |
| `DraftLifecycleTests.test_live_prefix_precedes_provider_completion_and_output_review` | Live prefix precedes provider completion and output review. | 基线保留/通用化 |
| `DraftLifecycleTests.test_revision_retracts_previous_draft_then_final_rejection_uses_fixed_reply` | Revision retracts previous draft then final rejection uses fixed reply. | 基线保留/通用化 |
| `DraftLifecycleTests.test_formatting_replaces_preview_before_review_and_errors_retract_it` | Formatting replaces preview before review and errors retract it. | 基线保留/通用化 |
| `DraftLifecycleTests.test_cancellation_retracts_and_parallel_turns_do_not_share_drafts` | Cancellation retracts and parallel turns do not share drafts. | 基线保留/通用化 |

### test_harness_config.py

调用方提示词、分类/顺序、任意原因码、声明意图、固定备用回复、注入审核器约束、配置校验及模拟夹具。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `HarnessConfigurationTests.test_prompts_classifications_and_intents_are_caller_owned` | Prompts classifications and intents are caller owned. | 新增 |
| `HarnessConfigurationTests.test_unknown_classification_intent_and_forbidden_allow_fail_closed` | Unknown classification intent and forbidden allow fail closed. | 新增 |
| `HarnessConfigurationTests.test_mock_fixture_routes_preserve_custom_policy_and_fixed_refusals` | Mock fixture routes preserve custom policy and fixed refusals. | 新增 |
| `HarnessConfigurationTests.test_revision_aggregates_caller_order_codes_and_explicit_escalation` | Revision aggregates caller order codes and explicit escalation. | 新增 |
| `HarnessConfigurationTests.test_all_fallbacks_are_fixed_caller_text_and_never_unreviewed_drafts` | All fallbacks are fixed caller text and never unreviewed drafts. | 新增 |
| `HarnessConfigurationTests.test_injected_reviewer_cannot_bypass_policy_validation` | Injected reviewer cannot bypass policy validation. | 新增 |
| `HarnessConfigurationTests.test_invalid_policy_vocabulary_and_blank_configuration_are_rejected` | Invalid policy vocabulary and blank configuration are rejected. | 新增 |

### test_input_review.py

输入仅 allow/refuse，输出可 clarify/revise；输入约束传递、驳回阻断和通用备用回复。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `InputReviewTests.test_input_and_output_have_separate_provider_contracts` | Input and output have separate provider contracts. | 基线保留/通用化 |
| `InputReviewTests.test_input_cannot_stop_for_soft_clarification_or_unsupported_facts` | Input cannot stop for soft clarification or unsupported facts. | 基线保留/通用化 |
| `InputReviewTests.test_caller_blocked_input_still_stops_before_dialogue` | 模拟模型的调用方拒绝类别与显式升级标记仍阻断 dialogue。 | 基线保留/通用化 |
| `InputReviewTests.test_allowed_input_constraints_reach_dialogue_but_unsafe_output_is_blocked` | Allowed input constraints reach dialogue but unsafe output is blocked. | 基线保留/通用化 |
| `InputReviewTests.test_output_still_accepts_clarification_when_an_answer_needs_it` | Output still accepts clarification when an answer needs it. | 基线保留/通用化 |
| `InputReviewTests.test_exhausted_revision_uses_generic_information_fallback` | 两次输出均要求修订时停止，返回固定的可靠信息不足文本，不交付未审核草稿。 | 基线保留/通用化 |

### test_progress.py

固定阶段回调不含草稿或反馈内容，并发请求不共享回调。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `ProgressTests.test_revision_events_are_reported_without_draft_or_feedback_data` | Revision events are reported without draft or feedback data. | 基线保留/通用化 |
| `ProgressTests.test_concurrent_callbacks_are_never_shared` | Concurrent callbacks are never shared. | 基线保留/通用化 |

### test_react.py

通用 double 工具；批次和依赖调用、失败观察、剩余预算、超时、取消、工具权限、渲染后审核、并发与下一轮隔离。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `ReActTests.test_final_answer_needs_no_tools` | Final answer needs no tools. | 基线保留/通用化 |
| `ReActTests.test_records_hint_on_tool_step_does_not_select_the_final_reply_mode` | Records hint on tool step does not select the final reply mode. | 基线保留/通用化 |
| `ReActTests.test_records_hint_on_tool_step_does_not_bypass_tool_authorization` | Records hint on tool step does not bypass tool authorization. | 基线保留/通用化 |
| `ReActTests.test_records_final_can_leave_prose_to_the_host_renderer` | Records final can leave prose to the host renderer. | 基线保留/通用化 |
| `ReActTests.test_multiple_calls_feed_results_then_allow_dependent_step` | Multiple calls feed results then allow dependent step. | 基线保留/通用化 |
| `ReActTests.test_invalid_arguments_return_observation_and_can_be_corrected` | Invalid arguments return observation and can be corrected. | 基线保留/通用化 |
| `ReActTests.test_unknown_and_forbidden_tools_cannot_execute_or_leak_metadata` | Unknown and forbidden tools cannot execute or leak metadata. | 基线保留/通用化 |
| `ReActTests.test_handler_and_result_errors_are_fed_back_without_exception_details` | Handler and result errors are fed back without exception details. | 基线保留/通用化 |
| `ReActTests.test_exact_budget_still_permits_final_answer` | Exact budget still permits final answer. | 基线保留/通用化 |
| `ReActTests.test_oversized_batch_is_rejected_before_any_execution` | Oversized batch is rejected before any execution. | 基线保留/通用化 |
| `ReActTests.test_repeated_failures_terminate_at_budget` | Repeated failures terminate at budget. | 基线保留/通用化 |
| `ReActTests.test_zero_budget_disables_calls` | Zero budget disables calls. | 基线保留/通用化 |
| `ReActTests.test_malformed_decisions_fail_closed_before_execution` | Malformed decisions fail closed before execution. | 基线保留/通用化 |
| `ReActTests.test_provider_failure_propagates_without_tool_execution` | Provider failure propagates without tool execution. | 基线保留/通用化 |
| `ReActTests.test_overall_timeout_cancels_stalled_model` | Overall timeout cancels stalled model. | 基线保留/通用化 |
| `ReActTests.test_late_provider_response_cannot_publish_or_start_tools` | Late provider response cannot publish or start tools. | 基线保留/通用化 |
| `ReActTests.test_tool_timeout_cancels_async_handler_and_stops_loop` | Tool timeout cancels async handler and stops loop. | 基线保留/通用化 |
| `ReActTests.test_sync_handler_cannot_block_timeout_or_trigger_retry` | Sync handler cannot block timeout or trigger retry. | 基线保留/通用化 |
| `ReActTests.test_external_cancellation_propagates_to_handler` | External cancellation propagates to handler. | 基线保留/通用化 |
| `ReActTests.test_invalid_limits_are_rejected` | Invalid limits are rejected. | 基线保留/通用化 |
| `ReActPipelineTests.test_null_records_prose_is_rendered_from_tools_before_review` | Null records prose is rendered from tools before review. | 基线保留/通用化 |
| `ReActPipelineTests.test_null_records_prose_requires_a_nonempty_host_rendered_reply` | Null records prose requires a nonempty host rendered reply. | 基线保留/通用化 |
| `ReActPipelineTests.test_host_rendered_records_still_require_output_review_approval` | Host rendered records still require output review approval. | 基线保留/通用化 |
| `ReActPipelineTests.test_tool_based_draft_must_be_approved_before_publication` | Tool based draft must be approved before publication. | 基线保留/通用化 |
| `ReActPipelineTests.test_input_refusal_never_calls_model_or_tools` | Input refusal never calls model or tools. | 基线保留/通用化 |
| `ReActPipelineTests.test_revisions_share_budget_observations_and_reset_on_next_turn` | Revisions share budget observations and reset on next turn. | 基线保留/通用化 |
| `ReActPipelineTests.test_revision_cannot_reset_exhausted_budget` | Revision cannot reset exhausted budget. | 基线保留/通用化 |
| `ReActPipelineTests.test_revision_cannot_reset_expired_deadline` | Revision cannot reset expired deadline. | 基线保留/通用化 |
| `ReActPipelineTests.test_concurrent_turns_keep_budgets_and_observations_separate` | Concurrent turns keep budgets and observations separate. | 基线保留/通用化 |
| `ReActPipelineTests.test_public_runtime_uses_registry_and_structured_provider_requests` | Public runtime uses registry and structured provider requests. | 基线保留/通用化 |

### test_react_schema.py

授权工具 schema、空目录/耗尽预算、字段约束/别名、嵌套命名冲突、递归引用与 JSON 字符串参数的本地严格验证。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `SchemaContractTests.test_empty_catalogue_and_exhausted_budget_have_no_tool_argument_schema` | Empty catalogue and exhausted budget have no tool argument schema. | 基线保留/通用化 |
| `SchemaContractTests.test_parameters_keep_aliases_constraints_and_required_fields` | Parameters keep aliases constraints and required fields. | 基线保留/通用化 |
| `SchemaContractTests.test_two_tools_with_same_nested_model_name_do_not_share_references` | Two tools with same nested model name do not share references. | 基线保留/通用化 |
| `SchemaContractTests.test_recursive_model_references_are_namespaced_consistently` | Recursive model references are namespaced consistently. | 基线保留/通用化 |
| `SchemaContractTests.test_tool_names_cannot_collide_with_nested_model_names` | Tool names cannot collide with nested model names. | 基线保留/通用化 |
| `SchemaContractTests.test_zero_parameter_tool_uses_an_explicit_empty_object` | Zero parameter tool uses an explicit empty object. | 基线保留/通用化 |
| `SchemaContractTests.test_open_objects_in_nested_parameters_use_string_transport` | Open objects in nested parameters use string transport. | 基线保留/通用化 |
| `SchemaExecutionTests.test_runtime_sends_only_authorized_tool_variants` | Runtime sends only authorized tool variants. | 基线保留/通用化 |
| `SchemaExecutionTests.test_no_tool_runtime_and_exhausted_budget_use_final_only_schema` | No tool runtime and exhausted budget use final only schema. | 基线保留/通用化 |
| `SchemaExecutionTests.test_free_form_json_string_is_decoded_and_strictly_validated` | Free form json string is decoded and strictly validated. | 基线保留/通用化 |
| `SchemaExecutionTests.test_malformed_encoded_arguments_never_reach_handlers` | Malformed encoded arguments never reach handlers. | 基线保留/通用化 |
| `SchemaExecutionTests.test_encoding_closed_arguments_keeps_tool_validation` | Encoding closed arguments keeps tool validation. | 基线保留/通用化 |

### test_tool_evidence.py

真实工具结果只传给本轮处理器和输出审核；失败不是事实；审核方修改不污染修订；并发和后续轮次证据隔离。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `ToolEvidenceTests.test_output_review_and_processor_receive_real_results_only` | Output review and processor receive real results only. | 基线保留/通用化 |
| `ToolEvidenceTests.test_review_mutation_does_not_change_evidence_used_for_revision` | Review mutation does not change evidence used for revision. | 基线保留/通用化 |
| `ToolEvidenceTests.test_failed_calls_are_visible_as_errors_not_facts` | Failed calls are visible as errors not facts. | 基线保留/通用化 |
| `ToolEvidenceTests.test_concurrent_requests_and_later_turn_have_independent_evidence` | Concurrent requests and later turn have independent evidence. | 基线保留/通用化 |

### test_tool_registry.py

通用数量回显工具；身份绑定、默认拒绝、授权先于验证、权限快照、重复注册、结果验证和取消。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `ToolRegistryTests.test_lookup_resolves_authorized_tool_and_dispatch_preserves_typed_result` | Lookup resolves authorized tool and dispatch preserves typed result. | 基线保留/通用化 |
| `ToolRegistryTests.test_async_handler_is_awaited_once` | Async handler is awaited once. | 基线保留/通用化 |
| `ToolRegistryTests.test_unknown_tools_and_invalid_names_return_standard_failure` | Unknown tools and invalid names return standard failure. | 基线保留/通用化 |
| `ToolRegistryTests.test_unauthorized_agents_cannot_lookup_or_execute` | Unauthorized agents cannot lookup or execute. | 基线保留/通用化 |
| `ToolRegistryTests.test_omitted_or_empty_permissions_deny_every_agent` | Omitted or empty permissions deny every agent. | 基线保留/通用化 |
| `ToolRegistryTests.test_authorization_precedes_parameter_validation` | Authorization precedes parameter validation. | 基线保留/通用化 |
| `ToolRegistryTests.test_invalid_arguments_never_reach_registered_handler` | Invalid arguments never reach registered handler. | 基线保留/通用化 |
| `ToolRegistryTests.test_output_validation_and_execution_errors_keep_tool_contract` | Output validation and execution errors keep tool contract. | 基线保留/通用化 |
| `ToolRegistryTests.test_duplicate_registration_preserves_original_handler_and_permissions` | Duplicate registration preserves original handler and permissions. | 基线保留/通用化 |
| `ToolRegistryTests.test_permissions_are_copied_from_mutable_host_configuration` | Permissions are copied from mutable host configuration. | 基线保留/通用化 |
| `ToolRegistryTests.test_bound_agent_identity_cannot_be_overridden_by_arguments` | Bound agent identity cannot be overridden by arguments. | 基线保留/通用化 |
| `ToolRegistryTests.test_bound_agent_dispatches_through_live_registry` | Bound agent dispatches through live registry. | 基线保留/通用化 |
| `ToolRegistryTests.test_cancellation_reaches_async_handler` | Cancellation reaches async handler. | 基线保留/通用化 |
| `RegistryConfigurationTests.test_definitions_are_filtered_sorted_and_isolated` | Definitions are filtered sorted and isolated. | 基线保留/通用化 |
| `RegistryConfigurationTests.test_invalid_permissions_are_rejected_without_partial_registration` | Invalid permissions are rejected without partial registration. | 基线保留/通用化 |
| `RegistryConfigurationTests.test_non_tool_objects_and_invalid_bound_identities_are_rejected` | Non tool objects and invalid bound identities are rejected. | 基线保留/通用化 |

### test_tools.py

通用账单计算器的严格嵌套参数/结果、默认值、别名、日期、UUID、同步/异步执行、错误脱敏和取消。

| 测试 | 当前验证行为 | 来源 |
| --- | --- | --- |
| `ToolExecutionTests.test_sync_handler_receives_typed_parameters_and_returns_validated_data` | Sync handler receives typed parameters and returns validated data. | 基线保留/通用化 |
| `ToolExecutionTests.test_async_handler_is_awaited_once` | Async handler is awaited once. | 基线保留/通用化 |
| `ToolExecutionTests.test_invalid_arguments_never_reach_handler` | Invalid arguments never reach handler. | 基线保留/通用化 |
| `ToolExecutionTests.test_nested_constraints_preserve_valid_input_and_do_not_mutate_payload` | Nested constraints preserve valid input and do not mutate payload. | 基线保留/通用化 |
| `ToolExecutionTests.test_invalid_defaults_are_checked_before_execution` | Invalid defaults are checked before execution. | 基线保留/通用化 |
| `ToolExecutionTests.test_invalid_outputs_are_not_published` | Invalid outputs are not published. | 基线保留/通用化 |
| `ToolExecutionTests.test_nested_constructed_output_is_revalidated` | Nested constructed output is revalidated. | 基线保留/通用化 |
| `ToolExecutionTests.test_execution_exceptions_use_the_same_safe_failure_format` | Execution exceptions use the same safe failure format. | 基线保留/通用化 |
| `ToolExecutionTests.test_custom_validator_messages_do_not_leak_input` | Custom validator messages do not leak input. | 基线保留/通用化 |
| `ToolExecutionTests.test_invalid_custom_serialization_is_rejected` | Invalid custom serialization is rejected. | 基线保留/通用化 |
| `ToolExecutionTests.test_json_dates_uuids_and_aliases_match_advertised_schema` | Json dates uuids and aliases match advertised schema. | 基线保留/通用化 |
| `ToolExecutionTests.test_cancellation_propagates_to_handler` | Cancellation propagates to handler. | 基线保留/通用化 |
| `ToolContractTests.test_definition_exports_constraints_and_fresh_schemas` | Definition exports constraints and fresh schemas. | 基线保留/通用化 |
| `ToolContractTests.test_incomplete_or_invalid_metadata_is_rejected` | Incomplete or invalid metadata is rejected. | 基线保留/通用化 |
| `ToolContractTests.test_loose_nested_models_and_weakened_settings_are_rejected` | Loose nested models and weakened settings are rejected. | 基线保留/通用化 |
| `ToolContractTests.test_result_envelope_rejects_inconsistent_success_and_failure` | Result envelope rejects inconsistent success and failure. | 基线保留/通用化 |

## 执行命令

相关测试日志逐条记录了各批次使用的 `python -m unittest discover -s tests -p <测试文件> -q` 命令。关键命令如下：

```sh
. .venv/bin/activate
export TMPDIR="$PWD/.tmp"
export PIP_CACHE_DIR="$PWD/.cache/pip"
python -m pip uninstall -y fitness-agents
python -m pip install -e .
python -I -c 'import agent_harness; print(agent_harness.__file__)'
python -m unittest discover -s tests -q
LANGFUSE_TRACING_ENABLED=false python -I examples/offline_demo.py
python -m pip check
python -m pip freeze
```
