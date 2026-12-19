# タスクレポートCLI

[English](TASK_REPORT.md)

`agent-usage-task-report` は指定した1件のCodexタスクについて、メタデータのみの小規模なJSONレポートを出力します。ダッシュボードの起動、SQLiteのオープン、料金の読み込み、ネットワーク通信は行いません。

非公式のSession logs形式に依存しているため、Codexの仕様変更によって読み取れなくなる可能性があります。取得したデータは自己責任でご利用ください。

<a name="operator-use"></a>

## 操作方法

プロジェクトの実行環境でタスク識別子と端末内のCodexセッションのルートを指定して実行します。

```sh
agent-usage-task-report --task-id TASK_IDENTIFIER --source-root "$HOME/.codex/sessions"
```

コマンドは最近変更された候補セッションファイルを優先し、制限付きの `session_meta.id` メタデータだけでタスクを探索します。タスクIDを含むファイルをすべて集計し、一致したJSONLファイルのみを完全に解析します。候補の探索が上限に達すると、レポートは `partial` のままとし、許可リストにある `candidate_file_limit` を理由とします。不明なタスクの場合は内容を含まないJSONレポートを出力し、`quality.status` を `not_found` として終了コード1を返します。

<a name="opt-in-health-metadata-schema-v3"></a>

## 任意のHealthメタデータスキーマ v3

既定のコマンドはスキーマv1、`--health` はスキーマv2のレポートを返します。観測レコードの件数、取得できたメタデータに基づく経過時間、フィールド別トークン統計を取得するには `--health-metadata` を使用します。

```sh
agent-usage-task-report --health-metadata --task-id TASK_IDENTIFIER --source-root "$HOME/.codex/sessions"
```

このオプションは `--health` と同時には使用できません。`agent_usage_insights.task_report.health_metadata` のバージョン3を出力します。固定のトップレベルフィールドは `task`、`history_quantity`、`elapsed_time`、`call_usage`、`health`、`availability`、`quality` です。`health` は既存のcompaction形式を含め、v2のHealth解決処理の概要を再利用します。

`history_quantity.record_counts` はタスクに一致したファイル内の許可リスト上のJSONLエンベロープの出現回数をレコードの種類別（`session_meta_records`、`turn_context_records`、`event_msg_records`、`response_item_records`、`token_usage_record_records`、`compacted_records`）に数えます。意味上のユーザー・アシスタントメッセージ数や全タスクturn数と同一とは見なしません。独立した `observed_token_usage_turn_id_count` はタスクに属する使用量レコードに現れた一意かつ有効なturn IDの数です。再開ファイルに重複して現れたレコードも観測の出現数として集計し、以下の呼び出し指標では厳密な解決処理により重複除去した集合を使用します。`unit`、`source`、`observed_at`、`coverage`、`reasons`、`limits` はこれらの範囲の制約を明示します。候補の探索自体にも1ファイル64レコード、候補ファイル4096件の上限があります。対象が存在しないことを証明できずに上限へ達した場合、完全な件数やnot foundではなくpartialのカバレッジを返します。

`elapsed_time.created_at` は該当タスクの明示的かつ有効な `session_meta.payload.created_at` のみから取得します。ファイルmtime、再開時刻、観測した最初のイベントをタスク作成時刻とはみなしません。作成時刻が存在しないか矛盾している場合、`elapsed_seconds` は理由付きで `null` となります。`observable_range` はスキャンした一致タスクレコードの有効な観測日時のうち最も古いものと最新のもの、その間隔を返します。この間隔はタスクの作成からの経過時間とは別です。経過時間は実時間（wall-clock）であり、アクティブな実行時間ではありません。

`call_usage` は明示的な `token_usage_record` エンベロープを用い、共通の厳密なHealth解決処理で所有者を検証し、重複を取り除き、順序を確定します。解決した直近の呼び出し1件と最新5件までを返します。各指標（`input_tokens`、`cached_input_tokens`、`output_tokens`、`total_tokens`）は個別のサンプル件数、中央値、サンプル内の最大値、傾向、カバレッジ、理由を持ちます。`total_tokens` は既存の定義 `input_tokens + output_tokens` を維持し、`cached_input_tokens` は入力トークン数の一部です。キャッシュ値の欠損・不正は `null` のままとし、そのフィールドのみカバレッジを低下させます。同一の応答IDに対するキャッシュ値が矛盾した場合、v3では該当応答の識別が未解決となります。v2の既存の解決処理は追加のキャッシュフィールドを無視するため、以前の呼び出し集合を保持します。ソースのカバレッジがpartialまたはunknownの場合、中央値と傾向は取得不可のままとし、`max_sampled` は明示的に選択したサンプル内に限定します。選択した呼び出しの順序に曖昧さがある場合、v3は特定の1件を最新とせず、曖昧な期間のサンプル最大値も出力しません。

`availability` マップは以下の4指標の状態を簡潔に提供します。

| 指標 | 根拠 | Unknown・Partial時の動作 |
| --- | --- | --- |
| `history_quantity` | 一致したローカルファイルにおける許可リストのエンベロープの出現回数と明示的に観測したturn ID | 一致したソースが見つからなければnull件数。制限、所有者の曖昧さ、不正レコード、探索の未完了はpartialの理由になる |
| `elapsed_time` | 明示的なタスクの `created_at` と収集観測時刻。取得不可の場合は観測した時刻の範囲 | 作成日時の証拠が欠損・矛盾・無効・観測日時以降の場合、作成時刻と経過時間はnull |
| `call_usage` | 厳密なHealth解決処理後のタスク所有の完了済み使用量レコード | キャッシュ値欠損時はフィールド別nullとカバレッジ。識別未解決や順序の曖昧さがある場合は完全なサンプルとしない |
| `compaction` | 既存の厳密なHealth compactionの概要 | 既存の確定件数nullと `known_count` を下限とする動作を維持 |

不明なタスクの場合は `quality.status: not_found` を返し終了コード1で終了します。探索やレコードが上限に達した場合に値をゼロに置き換えることはせず、理由付きのpartial／unknownとします。レポートにはプロンプト、応答、推論、ツール出力、認証情報、ソースパスを含めません。

合成した2呼び出しのセッションから得た、機密情報を含まないv3の完全な出力例です。現行実装が返すすべてのフィールドと入れ子のフィールドを含みます。値は例示で、生成元のカバレッジが不明な場合はpartialのままです。

```json
{
  "schema": "agent_usage_insights.task_report.health_metadata",
  "version": 3,
  "task": {
    "id": "TASK_IDENTIFIER",
    "observed_at": "2030-01-01T01:00:00Z"
  },
  "history_quantity": {
    "source": "matched local JSONL session envelopes for the exact task id",
    "observed_at": "2030-01-01T01:00:00Z",
    "unit": "allowlisted envelope records per matched file; resumed-file duplicates count as occurrences",
    "record_counts": {
      "session_meta_records": 1,
      "turn_context_records": 1,
      "event_msg_records": 1,
      "response_item_records": 1,
      "token_usage_record_records": 2,
      "compacted_records": 1
    },
    "observed_token_usage_turn_id_count": 2,
    "scanned_record_count": 7,
    "coverage": "complete",
    "reasons": [],
    "limits": {
      "candidate_files": 4096,
      "matched_files": 1,
      "records_per_file": 1000000,
      "characters_per_file": 536870912,
      "line_characters": 16777216,
      "discovery_record_limit_files": 0
    }
  },
  "elapsed_time": {
    "created_at": "2029-12-31T23:00:00Z",
    "creation_source": "session_meta.payload.created_at",
    "source": "explicit matched session metadata plus collection observation clock",
    "observed_at": "2030-01-01T01:00:00Z",
    "elapsed_seconds": 7200,
    "unit": "seconds",
    "elapsed_semantics": "wall_clock_elapsed_not_active_runtime",
    "observable_range": {
      "first_record_at": "2030-01-01T00:00:00Z",
      "last_record_at": "2030-01-01T00:08:00Z",
      "span_seconds": 480,
      "unit": "seconds between earliest and latest valid timestamps in scanned task records"
    },
    "coverage": "complete",
    "reasons": [],
    "limits": {
      "candidate_files": 4096,
      "matched_files": 1,
      "records_per_file": 1000000,
      "characters_per_file": 536870912,
      "line_characters": 16777216,
      "discovery_record_limit_files": 0
    }
  },
  "call_usage": {
    "source": "task-owned token_usage_record envelopes resolved by the shared strict Health resolver",
    "observed_at": "2030-01-01T01:00:00Z",
    "unit": "tokens per completed call; cached_input_tokens is a subset of input_tokens",
    "latest_completed_call": {
      "observed_at": "2030-01-01T00:03:00Z",
      "input_tokens": 20,
      "cached_input_tokens": 2,
      "output_tokens": 2,
      "total_tokens": 22
    },
    "recent_completed_calls": {
      "call_sample_size": 2,
      "window_limit": 5,
      "window": "latest strictly ordered and deduplicated completed calls",
      "metrics": {
        "input_tokens": {
          "sample_size": 2,
          "median": null,
          "max_sampled": 20,
          "trend": "insufficient_data",
          "coverage": "partial",
          "reasons": [
            "producer_coverage_unknown"
          ]
        },
        "cached_input_tokens": {
          "sample_size": 2,
          "median": null,
          "max_sampled": 2,
          "trend": "insufficient_data",
          "coverage": "partial",
          "reasons": [
            "producer_coverage_unknown"
          ]
        },
        "output_tokens": {
          "sample_size": 2,
          "median": null,
          "max_sampled": 2,
          "trend": "insufficient_data",
          "coverage": "partial",
          "reasons": [
            "producer_coverage_unknown"
          ]
        },
        "total_tokens": {
          "sample_size": 2,
          "median": null,
          "max_sampled": 22,
          "trend": "insufficient_data",
          "coverage": "partial",
          "reasons": [
            "producer_coverage_unknown"
          ]
        }
      }
    },
    "coverage": "partial",
    "reasons": [
      "producer_coverage_unknown"
    ],
    "limits": {
      "candidate_files": 4096,
      "discovery_records_per_file": 64,
      "session_records": 1000000,
      "session_chars": 536870912,
      "recent_calls": 5,
      "candidate_files_scanned": 1,
      "matched_sessions": 1,
      "discovery_record_limit_files": 0
    }
  },
  "health": {
    "version": 1,
    "collected_at": "2030-01-01T01:00:00Z",
    "history_scope": "locally_observed_history",
    "recent_calls": {
      "sample_size": 2,
      "median_total_tokens": null,
      "trend": "insufficient_data",
      "latest_call_at": "2030-01-01T00:03:00Z",
      "coverage": "partial",
      "reasons": [
        "producer_coverage_unknown"
      ],
      "crosses_compaction_boundary": null
    },
    "compaction": {
      "count": null,
      "known_count": 1,
      "latest_at": null,
      "coverage": "partial",
      "reasons": [
        "producer_coverage_unknown"
      ]
    }
  },
  "availability": {
    "history_quantity": {
      "coverage": "complete",
      "reasons": []
    },
    "elapsed_time": {
      "coverage": "complete",
      "reasons": []
    },
    "call_usage": {
      "coverage": "partial",
      "reasons": [
        "producer_coverage_unknown"
      ]
    },
    "compaction": {
      "coverage": "partial",
      "reasons": [
        "producer_coverage_unknown"
      ]
    }
  },
  "quality": {
    "status": "partial",
    "collection_limits": {
      "candidate_files": 4096,
      "discovery_records_per_file": 64,
      "session_records": 1000000,
      "session_chars": 536870912,
      "recent_calls": 5,
      "candidate_files_scanned": 1,
      "matched_sessions": 1,
      "discovery_record_limit_files": 0
    }
  }
}
```

固定のレポート形式は以下のとおりです。

```json
{
  "schema": "agent_usage_insights.task_report",
  "version": 1,
  "task": {
    "id": "TASK_IDENTIFIER",
    "observed_at": "ISO-8601 timestamp",
    "model": "string or null",
    "reasoning": "string or null"
  },
  "latest_completed_call": {
    "input_tokens": "integer or null",
    "cached_input_tokens": "integer or null",
    "output_tokens": "integer or null",
    "total_tokens": "integer or null"
  },
  "recent_completed_calls": {
    "sample_size": "integer",
    "median_total_tokens": "number or null",
    "max_total_tokens": "integer or null",
    "trend": "up, down, flat, or insufficient_data"
  },
  "compaction": {"count": "integer", "latest_at": "ISO-8601 timestamp or null"},
  "quality": {
    "status": "complete, partial, missing, or not_found",
    "reasons": ["allowlisted quality reason"],
    "collection_limits": {"bounded numeric limits": "..."}
  }
}
```

モデル、推論強度、呼び出し、compactionの値が欠損している場合は `null` を使用します。プロンプト、応答、推論ブロック、ツール出力、シェルのスナップショット、パス、認証情報、ダッシュボードのスナップショットから値を推定しません。直近の呼び出し統計には最新5件までのトークン数ポイントを使用します。このレポートは読み取り専用で、1タスクの使用量およびHealthメタデータを提供します。

<a name="opt-in-conversation-health-schema-v2"></a>

## 任意のConversation Healthスキーマ v2

[API仕様のConversation Health](API_CONTRACT.ja.md#conversation-health)も参照してください。

上記の既定コマンドは常に固定形式のスキーマv1レポートを出力します。別個のConversation Healthレポートを要求するには `--health` を明示的に指定します。

```sh
agent-usage-task-report --health --task-id TASK_IDENTIFIER --source-root "$HOME/.codex/sessions"
```

このモードではv1のフィールドや値は変わりません。明示的な完了済み `token_usage_record` エンベロープと共通のHealth解決処理を使用します。旧 `event_msg.token_count` の概要だけでは適格な呼び出しになりません。追加のv2形式は以下のとおりです。

```json
{
  "schema": "agent_usage_insights.task_report.health",
  "version": 2,
  "task": {"id": "TASK_IDENTIFIER", "observed_at": "ISO-8601 timestamp"},
  "health": {
    "version": 1,
    "collected_at": "ISO-8601 timestamp or null",
    "history_scope": "locally_observed_history",
    "recent_calls": {
      "sample_size": "integer",
      "median_total_tokens": "number or null",
      "trend": "up, down, flat, or insufficient_data",
      "latest_call_at": "ISO-8601 timestamp or null",
      "coverage": "complete, partial, or unknown",
      "reasons": ["allowlisted reason"],
      "crosses_compaction_boundary": "boolean or null"
    },
    "compaction": {
      "count": "integer or null",
      "known_count": "integer lower bound",
      "latest_at": "ISO-8601 timestamp or null",
      "coverage": "complete, partial, or unknown",
      "reasons": ["allowlisted reason"]
    }
  },
  "quality": {"status": "complete, partial, or unknown", "collection_limits": {}}
}
```

`--health` にはv1収集側と同じ候補ファイル、レコード、行、セッションサイズ、5呼び出しの上限があります。許可リストにある識別子、日時、トークン数、compactionマーカーだけを読み込みます。SQLiteデータベース、サーバー、フロントエンド、料金プロファイルを開かず、ネットワーク接続も行いません。ソースパス、応答ID、マーカー本文、プロンプト、応答、推論、ツール出力、認証情報はv2レポートに含めません。呼び出しカバレッジがpartialまたはunknownの場合、中央値はnull、傾向は `insufficient_data` となります。同じくcompactionカバレッジがpartialまたはunknownの場合、確定件数はnullで、`known_count` は観測された下限値として扱い、完全な履歴として表示しません。ベストエフォートで生成されるレコードだけではソースの完全なカバレッジは確定できません。
