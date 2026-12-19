# Runfacet API仕様

[English](API_CONTRACT.md)

ダッシュボードのAPIは `/api/v1` を使用します。任意のローカルOpenTelemetry受信機能は `/v1/logs` を使用します。スナップショットデータは不変で、1レスポンス内のすべてのダッシュボードセクションは同じ `snapshot_id` を共有します。

## `GET /api/v1/health`

ソースの本文を読み込まずにアプリケーション、データベース、アダプターの状態を返します。

## `GET /api/v1/readiness`

ソースログを更新せず、ダッシュボードのアセットと設定済みデータベースを確認します。`{"status":"ready"}` または利用不能時にHTTP 503を返します。

## `GET /api/v1/data-sources`

設定済みのデータソース識別子 `default` と `available` を返します。snapshot、snapshot-status、refresh、compatibility-check、pricing-profileの各エンドポイントでは、対象ソースの設定がある場合に `usage_source=codex-hook` または `usage_source=session-jsonl` を指定できます。省略すると既定のソースを使用し、未設定のソースを指定するとHTTP 409を返します。

## `GET /api/v1/snapshot-status`

保存済みの `snapshot_id`、`generated_at`、`collection_checked_at` を返します。保存済みスナップショットがない場合はすべてnullになります。定期収集が無効または未記録の場合も `collection_checked_at` はnullになります。保存データベースを読めない場合はHTTP 503を返します。

## `POST /v1/logs`

ローカルのHookテレメトリー受信が有効な場合に使用できます。ローカルのエクスポーターから非圧縮OTLP JSONを受け付けます。設定と対象範囲は[使用量データソースとテレメトリー](USAGE_SOURCES.ja.md)を参照してください。

## `GET /api/v1/snapshot`

クエリパラメーター：

- `period`：通常のアプリの起動経路は `30m`、`1h`、`3h`、`12h`、`24h`、`3d`（直近72時間）に対応します。既定は `3d`。自動集計間隔は短い2期間が1分、以降順に5分、15分、30分、2時間です。未対応の期間は422を返します。明示的に `create_app(recent_only=False, usage_source="session-jsonl")` を構築した場合は `7d`／`30d`／`90d`、既定 `90d` を維持しています。無制限の全期間リクエストはありません。
- `metric`：`tokens`、`cost`。既定は `tokens`。
- `series_breakdown`：`total`、`model`、`model_reasoning`、`project`。既定は `total`。上段の時系列グラフのみに適用され、下段の `breakdown` グラフとは独立しています。合計以外の表示では選択した `metric` の順に最大10系列を返し、Total系列は含めません。
- `include_series_variants`：任意のブール値。既定は `false`。同じレスポンスで上段グラフの内訳を切り替えるには `true` を指定します。
- `breakdown`：`model`、`model_reasoning`、`project`。既定は `model`。`model_reasoning` はモデルと推論強度の組み合わせごとに集計し、推論強度単独をグラフの内訳として公開しません。
- `include_breakdown_variants`：任意のブール値。既定は `false`。同じレスポンスで下段グラフの内訳を切り替えるには `true` を指定します。
- `project`、`model`、`reasoning`：任意の正確な正規化済みの値。同じパラメーターを繰り返すと複数の値を選択できます。
- `sort`：許可リストにある会話テーブルの列。既定は `total_tokens`。
- `direction`：`asc`、`desc`。既定は `desc`。
- `limit`：`25`、`50`、`100`、`all`。既定は `50`。Webダッシュボードでは数値を使用します。既存API利用者は引き続き `all` を指定できます。
- `page`：正の整数。既定は `1`。指定ページが利用可能ページ数を超える場合、最後のページを使用します。結果が空の場合と `limit=all` の場合はそれぞれ1ページです。
- `start`、`end`：オプションのタイムゾーン付きISO-8601の瞬間。指定時は両方必須で、`start` は `end` より前、経過時間を含む期間とし、通常の直近ストアでは両端が直近72時間内に収まる必要があります。カスタム期間は `period` より優先され、旧ファクトリーの上限は90日を維持します。[データの保持期間](../RECENT_WINDOW.ja.md)を参照してください。
- `interval_minutes`：任意の集計間隔。最大60集計単位になる対応間隔に限定されます。間隔を明示したプリセットまたは2つの短いプリセットでは、直近期間の開始時点から集計し、各区間の終了時刻を含みます。短い2つのプリセットではそれぞれ30個、60個の1分単位を返します。従来のプリセットで自動間隔を使う場合はUTC基準の単位を維持します。日付範囲を明示した場合は両端を含むUTC基準の単位を使い、既定は条件を満たす最小間隔です。

範囲を絞ったリクエストでは、`conversations`、`stats`、`series`、`breakdown` はすべてメタデータによる絞り込み後の選択期間内のトークン差分から求めます。その期間内にトークンイベントのない会話は省きます。`filter_options` は完全なスナップショットから取得できる値を保持するため、絞り込み後も選択肢を追加できます。`model_last_used_at` は正規化したモデルIDと完全なスナップショットにおける最新の観測済み `token_snapshots.observed_at` を対応付けます。トークンポイントを観測していないモデルは `null` です。これは範囲の制限がある使用量タイムラインのメタデータであり、モデルの会話の最終更新時刻を示すものではありません。

同じディメンション内の複数の値はOR、異なるディメンション間はANDで処理します。ディメンションを省略するとすべての値を選択します。

```text
?project=Project+Alpha&project=Project+Beta&reasoning=high&reasoning=xhigh
```

レスポンスの例：

```json
{
  "snapshot_id": "opaque-string",
  "generated_at": "2026-09-12T00:00:00Z",
  "source_status": "supported",
  "currency": "USD",
  "pricing": {
    "source": "bundled",
    "provenance": "bundled-defaults",
    "schema_version": 1,
    "profile_version": "example-standard",
    "currency": "USD",
    "effective_from": "2026-09-01",
    "priced_models": 1
  },
  "compatibility": {"status": "unchecked"},
  "priced_coverage": 1.0,
  "series": [{"bucket": "2026-09-12T00:00:00Z", "tokens": 0, "cost": 0.0}],
  "series_breakdown": "total",
  "series_groups": [],
  "series_interval_minutes": 120,
  "breakdown": [{"key": "gpt-example", "label": "gpt-example", "tokens": 0, "cost": 0.0}],
  "stats": {
    "sessions": 0,
    "total_tokens": 0,
    "today_tokens": 0,
    "estimated_cost": 0.0,
    "cache_hit_rate": null,
    "incomplete_sessions": 0
  },
  "filter_options": {"projects": [], "models": [], "model_last_used_at": {}, "reasoning": []},
  "conversations": [],
  "total_conversations": 0,
  "total_groups": 0,
  "conversation_page": 1,
  "conversation_pages": 1,
  "findings": []
}
```

`series` は各レスポンスで従来互換の合計系列を保持します。`series_groups` は `total` 表示では空です。それ以外の表示では `key`、`label`、順位付けした期間の `tokens` と `cost`、`series` とまったく同じゼロ補完された集計単位を使用する `points` を含む最大10オブジェクトを返します。ランキング、ポイント、合計は選択期間とメタデータの絞り込みを適用してから求めます。Model × Reasoningのラベルには `model · reasoning` を使用します。
要求された場合、`series_variants` は同じスナップショット、期間、指標、絞り込みに対する `model`、`model_reasoning`、`project` のグループ配列を含みます。各配列は対応する `series_groups` と同じ形式・順位になります。
要求された場合、`breakdown_variants` は同じスナップショット、期間、絞り込みの `model`、`model_reasoning`、`project` の内訳配列を含みます。選択したディメンションは `breakdown` にも残ります。各配列は選択指標ごとにグループを順位付けするためのトークンと費用のフィールドを含みます。

<a name="conversation-health"></a>

### Conversation Health

各会話項目には追加の `health` メタデータが含まれることがあります。期間、プロジェクト、モデル、推論、ソート、行数の各絞り込み前の、端末内で観測したソース母集団全体から計算します。それらの絞り込みは返す行だけを制御します。既存のTokens／Costと `stats` の意味は変わりません。不変のスナップショットから同じ `health` オブジェクトを返し、行ごとのエンドポイントの呼び出しやソースログの読み取りは行いません。

```json
{
  "version": 1,
  "collected_at": "ISO-8601 timestamp or null",
  "history_scope": "locally_observed_history",
  "recent_calls": {
    "sample_size": 5,
    "median_total_tokens": 1200,
    "trend": "up",
    "latest_call_at": "ISO-8601 timestamp or null",
    "coverage": "complete, partial, or unknown",
    "reasons": [],
    "crosses_compaction_boundary": "boolean or null"
  },
  "compaction": {
    "count": "integer or null",
    "known_count": "integer lower bound",
    "latest_at": "ISO-8601 timestamp or null",
    "coverage": "complete, partial, or unknown",
    "reasons": []
  },
  "descendants_compaction": {
    "count": "integer or null",
    "known_count": "integer lower bound",
    "latest_at": "ISO-8601 timestamp or null",
    "coverage": "complete or partial",
    "reasons": []
  }
}
```

`descendants_compaction` は主要会話の行に存在し、その会話自身を除く既知の子孫会話を数えます。直近の呼び出し統計では常に当該行自身の適格な呼び出しを使用します。`collected_at` は該当会話の正規化したソースレコードについて永続化された最終収集・更新時刻です。料金のみの再構築では更新されません。Unknown／Partialの中央値と傾向は確定値として表示せず、Partialの件数を正確な件数として扱いません。Healthの対象は端末内で観測した履歴であり、削除済みまたは利用不可のソースは含みません。

<a name="usage-characteristics"></a>

### 使用量の特徴

返された会話行に加わる `usage_characteristics` オブジェクトは、選択期間内の正規化したトークン差分と、対応する所有者単位の観測済みHealth呼び出しを集計します。絞り込み時にソースログを読まず、不変のスナップショットから提供します。内部の呼び出し集計がない旧スナップショットでは応答件数と平均をUnknownとします。

`input_tokens`、`output_tokens`、`cached_input_tokens`、`cache_write_tokens` は選択期間とメタデータの絞り込みに従います。`non_cached_input_tokens` は入力からキャッシュ入力を引いた値（キャッシュ書き込み入力を含む）、`ordinary_input_tokens` は入力からキャッシュ入力とキャッシュ書き込み入力を引いた値です。親グループの行では親と表示中のサブエージェントを使用量の合計に含みます。応答件数と平均は行の所有者自身の呼び出しのみを対象とします。ModelやReasoningの絞り込みによる帰属は行わず、UI上でその制約を明示します。

`responses` オブジェクトには `observed_count`、`known_count`、`average_input_tokens`、`coverage`、`reasons`、`model_reasoning_attribution: "unavailable"` が含まれます。完全な期間では件数ゼロと平均nullを返すことがあります。Partialでも適切に解決・観測された呼び出しは数値を返してPartialと表示します。母集団の証拠がない場合や識別・所有関係に矛盾がある場合はUnknownです。Partialでの既知件数は下限値です。平均入力は一致する適格な呼び出しから計算し、集計入力を応答件数で割る方法は使いません。件数と平均は呼び出し順に依存しないため、順序の矛盾は影響しません。

正規化されたモデル名の1つ以上について料金表が存在しない場合、`priced_coverage` は単価のある会話のトークン数で加重したカバレッジを返し、`findings` にはその割合と単価未設定のモデル名を含んだ短い1件の検出事項が入ります。モデルのメタデータだけから生成し、プロジェクト名、パス、ID、ソース本文は含みません。会話行の欠損単価は `null` とし、費用ゼロとして扱いません。`currency` と `pricing` はスナップショットの構築に使用したプロファイルを表します。ローカルプロファイルのパスや料金テーブルを公開しません。

各会話には正規化したメタデータのみが含まれます。

```json
{
  "id": "normalized-id",
  "thread_id": "validated-id-or-null",
  "title": "non-prompt-derived display value",
  "project": "project-name-or-unknown",
  "model": "model-id-or-unknown",
  "reasoning": "effort-or-unknown",
  "updated_at": "2026-09-12T00:00:00Z",
  "input_tokens": 0,
  "cached_input_tokens": 0,
  "cache_write_tokens": 0,
  "output_tokens": 0,
  "reasoning_tokens": 0,
  "total_tokens": 0,
  "estimated_cost": null,
  "quality": "complete",
  "quality_reasons": [],
  "quality_diagnostics": [],
  "agent_kind": "primary",
  "agent_nickname": null,
  "agent_workstream": null,
  "parent_thread_id": null,
  "agent_depth": null
}
```

利用可能な場合、`title` と `project` はローカルのCodexメタデータストアでスレッドIDを使って解決します。長さを制限したタスク `name`、明示的なローカルのスレッドとプロジェクトの割り当て、プロジェクト名のフィールドのみを使用します。ストアが存在しないか破損している場合はrolloutメタデータおよび既存の生成済みセッションタイトルにフォールバックします。プロンプト由来のタイトル・プレビューフィールドとメタデータのblobは読み取らず、返しません。

プロジェクト解決ではcwdのベース名より、所有者の明示的なDesktop、プロジェクトテーブル、JSONでのプロジェクト割り当てを優先します。未割り当ての内部SUBに明示的な `parent_thread_id` がある場合は、期間・プロジェクト・モデルの絞り込み前に親の有効なProjectを継承します。多階層のリンクも同じルールで解決します。異なる割り当てのあるSUBは自身のProjectを維持します。親の欠損・曖昧さ、自己リンク、循環の場合は自身のcwdまたはUnknownへの安全なフォールバックを維持します。由来不明のキャッシュ済みProjectはcwd由来だと推定せず保持します。そのため現在のメタデータにないSUBは異なるキャッシュ済み名称を維持する場合があります。プロジェクトの接頭辞とタスク・エージェントのタイトルはエイリアスとして使いません。

収集スナップショットの構築と既存のWeb即時メタデータ反映には同じ内部解決処理を使用します。由来タグは公開フィールドではなく、スキーマ移行は必要ありません。各所有者はProject内訳、系列、全体統計に一度だけ寄与し、親の包括合計は表示専用です。読み取り専用のNativeヘルパーにはメタデータやソースへのアクセスを追加せず、保存済みスナップショットで解決されたProjectを使います。通常の全体収集では正規化した所有者に変更がなくても最新の解決結果を公開します。変更がないactiveの更新では以前のスナップショットを再利用できます。そのためメタデータだけの変更はNative向けの対応するスナップショットが公開される前にWebに表示されることがあります。古いキャッシュの由来を文字列のヒューリスティックや履歴の書き換えで復元することはできません。

内部サブエージェントのセッションについては、アダプターは `session_meta.source.subagent.thread_spawn` 配下の明示的な起動識別フィールドのみを取得します。ニックネーム、`agent_path` の末尾の作業系統、親スレッドID、制限された深さが対象です。一覧ではこれらを使って短い `SUB` マーカーと識別しやすいニックネーム／作業系統ラベルを表示します。プロンプトや応答内容から用途を推定しません。

会話のソートとページ送りはグループ単位で行います。主要会話の行と絞り込み後に到達可能なすべての子孫が1グループとなります。親が欠損しているか循環するSubメタデータは安全な1行の孤立グループとします。複数行から成る主要会話は `group_aggregate`、`group_child_count`、`own_total_tokens`、`own_estimated_cost` と、包括したトークン・費用フィールドを含む表示専用の集計として返します。返された各子孫は直接の `parent_thread_id` を保持し、表示のグループ化に使う `group_root_thread_id` を受け取ります。`total_groups` はソート可能なグループの数を示し、`total_conversations` およびStats、系列、内訳は各ソース会話を1回だけ集計します。

Webの新規起動とMacの管理下の収集ではCodex Hookが既定です。記録された使用量と利用可能なOpenTelemetryの推論強度を反映します。独立したローカルのタイトル索引で会話名を取得できます。Hookの収集ではHookデータベースから使用量を取得し、Session logsは読み取りません。新たなHook収集では内部形式に依存しない `hook:` IDとnullの `thread_id` を持つ独立した会話行を公開します。

Webは起動時に設定されたソースを収集します。ソース選択が有効でSession logsを明示選択するとそのソースを別に読み取り、メタデータにより `SUB` と `SIDE` のラベルに親や付属スレッドの関係を提供できる場合があります。

Codex Hookの会話行の `reasoning` は選択範囲で既知の推論強度が1種類ならその値、2種類以上であれば `mixed`、確認済みの推論強度がなければ `unknown` です。`hook_effort_coverage` はその範囲の記録済みリクエストの `known_count` と `observed_count` を返します。リクエスト単位のEffortの絞り込み、系列、内訳には個別の `unknown` 区分を維持します。

`quality` はパーサーのカバレッジを示します。`complete` は通常の状態で、会話UIでは省略します。`partial` は1件以上のレコードを省略したかソース解析が安全上の上限で停止したことを示し、合計が不完全な可能性があります。`quality_reasons` には許可リストの理由コード（`legacy_partial`、`malformed_record`、`oversized_record`、`record_limit`、`session_character_limit`、`token_point_limit`）のみを含みます。一覧UIは小さな警告アイコン1つを表示し、会話明細パネルで理由を説明します。理由のない古いスナップショットはUIを失敗させずに `legacy_partial` として読み取ります。次回の明示的な更新で該当する旧partialソースを一度だけ再解析し、許可リストにある具体的な理由を記録します。期間や絞り込みの変更では実行しません。1レコードの上限は16 MiBです。以前のより低い上限で保存した `oversized_record` の診断がある場合はソースを一度だけ古い状態とみなし、ファイルサイズや変更時刻が同じでも次の更新で再解析します。

`quality_diagnostics` はpartial行の後方互換性がある詳細リストです。各項目は許可リストの `reason`、適用した数値 `configured_limit`、`occurrence_count`、任意のプライバシーに配慮した `provenance`（`file` はベース名、ほかに行と日時）を含みます。ソース本文や絶対パスは含みません。明細パネルは影響の概要を表示し続け、技術的フィールドは入れ子の開閉領域に配置します。

## `POST /api/v1/refresh`

`mode=full`（既定）または `mode=active` を受け付けます。Codex Hookでは両モードとも同じ範囲の記録を読み取ります。Session logsではFullがソースツリーを探索し、変更ファイルの増分スキャンと削除済みソースの整合を行い、スナップショットをアトミックにコミットします。Activeは最近把握した通常の非symlinkファイルの限定集合のみを再検証・スキャンし、新規ファイルの探索や削除済みソースの整合は行いません。重複する更新は直列化されます。

通常のWebサーバーは設定済みソースを30秒ごとに収集します。選択中のソースでサーバー側の定期収集が有効な場合、画面の自動更新はsnapshot-statusを確認し、IDが変化したら新しいスナップショットを取得します。それ以外ではLive設定が5秒ごとにactiveを、6回に1回fullを要求します。

## `POST /api/v1/compatibility-check`

Codex Hookでは範囲を限定した記録を確認し、`status`、`usage_source`、`observed_attempts`、`attempts_with_usage`、`population_coverage` を返します。記録が利用できない場合はHTTP 503を返します。

Session logsでは明示的な読み取り専用のスキーマ調査を行います。レスポンスと後続のプロセス内スナップショットのcompatibilityオブジェクトには、状態、認識済み・未認識レコードの件数、確認したファイル、最終調査日時、カバレッジを含みます。未知の形式は件数だけを数え、元の値を返しません。通常のスナップショットリクエストや定期収集ではこの追加調査を行いません。

<a name="pricing-profile-endpoints"></a>

## 料金プロファイルのエンドポイント

料金プロファイルは端末内だけで扱います。クラウドへ送信することはなく、ファイルシステムのパスをAPIで返しません。

`GET /api/v1/pricing-profile` は `{ "pricing": ..., "profile": ..., "profile_digest": "<sha256>" }` を返します。`pricing` はスナップショットレスポンスに表示した有効なソースと出典、`profile` は同梱既定値を含む編集可能な完全なJSONです。どちらのオブジェクトもファイルシステムのパスを含みません。

`profile_digest` はキーをソートしコンパクトなJSONセパレーターでシリアライズした、検証済みプロファイルのSHA-256の16進ダイジェストです。PUTで任意の `If-Match: <sha256>` を指定すると適用時の変更ロック下でこのトークンを比較します。一致しなければファイルと有効プロファイルを変更せずHTTP 409を返します。ヘッダーのないリクエストは従来どおり無条件で処理します。これは同時変更の確認用であり、カタログの真正性の検証ではありません。

`PUT /api/v1/pricing-profile` は下記のJSON文書の形式のみを受け付け、厳密な検証の後にアトミックに適用します。

```json
{
  "schema_version": 1,
  "profile_version": "team-budget-2026-10",
  "currency": "JPY",
  "effective_from": "2026-10-01",
  "model_rates": {
    "gpt-5.6-sol": {"input": 8.0, "cached_input": 0.8, "cache_write": 10.0, "output": 40.0}
  }
}
```

トップレベルと各単価のすべてのキーが必須です。未知のキー、不正なモデルID、無効な日付、ブール値、負数、非有限数、数値以外の単価はHTTP 422で拒否します。更新失敗時は永続化済みファイルと有効なプロファイルの両方を維持します。更新成功時はソースログの再読込をせずに正規化したローカルデータの費用を再計算し、新しい `snapshot_id`、`pricing`、有効な `profile` 全体を返します。プロファイルファイルの適用とスナップショットの再構築は1操作として扱い、再構築に失敗すると以前の有効プロファイルとローカルファイルの正確な内容を復元します。`DELETE /api/v1/pricing-profile` も同じロールバック動作で同梱の既定値を復元します。

`profile_version` は制御文字のない印字可能なテキストである必要があります。プロファイルのモデル項目数は最大128、100万トークンあたりの各単価は有限・非負で `1000000000000` 以下です。これらの範囲により受理したトークンカウンターから集計した費用をJSONで安全に表現できます。

リクエスト本文はJSON解析前に最大1 MiBを読み取ります。それより大きい本文にはHTTP 413、不正なJSONやオブジェクトでないJSONにはHTTP 422を返します。この上限を超える既存の通常ローカルプロファイルファイルは読み込みません。読み込みが有効なファイルは所有者専用モードに変更し、変更に失敗すれば同梱の既定値を維持します。

`effective_from` は料金表の日付です。その日付より前の使用量を含め、選択された期間全体に有効な単価を適用します。

削除操作ではローカル上書きを取り除き、不変の同梱既定値で現在のスナップショットの費用を再計算します。

## `POST /api/v1/update-check`

Webダッシュボードでユーザーが明示的に操作したときに呼び出し、端末内で `{"status":"current","source":"local-manifest"}` を返します。実際に新しいバージョンが公開されたかどうかは、[Releases](https://github.com/exaedge/Runfacet/releases/latest)で確認してください。

<a name="security-headers"></a>

## セキュリティヘッダー

- `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'`
- `X-Content-Type-Options: nosniff`
- `Referrer-Policy: no-referrer`
- ワイルドカードCORSは使用しない
- ループバック外のHostと許可されていないOriginの値を拒否する
