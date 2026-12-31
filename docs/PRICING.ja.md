# API料金換算の出典

Mac版ではCodexとClaude Codeの料金をまとめて更新できます。自動確認は初期設定でオフです。有効にすると24時間ごとにGitHubで更新を確認します。署名を検証した料金表の変更内容を確認し、手動で適用します。直前の料金表に戻すこともできます。推定費用はAPI料金に基づく参考値で、サブスクリプションの請求額とは異なります。

[English](PRICING.md)

- カタログ確認日：2026-12-13
- プロファイルバージョン：`2026-12-13-standard`
- カタログ採用日／適用日：2026-12-13（料金表の出典情報。モデルのリリース日とは別）
- 通貨：USD
- 単位：テキストトークン1,000,000あたりのUSD
- 料金区分：Standardの短いコンテキスト向けAPI料金（キャッシュ書き込みは30分）

| モデル | 入力 | キャッシュ入力 | キャッシュ書き込み | 出力 | 出典 |
|---|---:|---:|---:|---:|---|
| `gpt-6.3-astra` | 8.00 | 0.40 | 10.00 | 40.00 | [OpenAIのモデルページ](https://developers.openai.com/api/docs/models/gpt-6.3-astra) |
| `gpt-6.2-sol` | 2.00 | 0.10 | 2.50 | 10.00 | [OpenAIのモデルページ](https://developers.openai.com/api/docs/models/gpt-6.2-sol) |
| `gpt-6.2-astra` | 8.00 | 0.40 | 10.00 | 40.00 | [OpenAIのモデルページ](https://developers.openai.com/api/docs/models/gpt-6.2-astra) |
| `gpt-6-astra` | 10.00 | 1.00 | 12.50 | 50.00 | [OpenAIのモデルページ](https://developers.openai.com/api/docs/models/gpt-6-astra) |
| `gpt-6.1-sol` | 2.00 | 0.10 | 2.50 | 10.00 | [OpenAIのモデルページ](https://developers.openai.com/api/docs/models/gpt-6.1-sol) |
| `gpt-6.1-terra` | 1.00 | 0.05 | 1.25 | 5.00 | [OpenAIのStandard料金表](https://developers.openai.com/api/docs/pricing) |
| `gpt-6-sol` | 2.00 | 0.20 | 2.50 | 10.00 | [OpenAIのモデル比較](https://developers.openai.com/api/docs/models/compare?model=gpt-6-sol) |
| `gpt-6-luna` | 0.10 | 0.01 | 0.125 | 0.50 | [OpenAIのモデルページ](https://developers.openai.com/api/docs/models/gpt-6-luna) |
| `gpt-5.6-sol` / `gpt-5.6` | 5.00 | 0.50 | 6.25 | 30.00 | [OpenAIのモデルページ](https://developers.openai.com/api/docs/models/gpt-5.6-sol) |
| `gpt-5.6-terra` | 2.00 | 0.20 | 2.50 | 12.00 | [OpenAIのモデル比較](https://developers.openai.com/api/docs/models/compare) |
| `gpt-5.6-luna` | 0.20 | 0.02 | 0.25 | 1.20 | [OpenAIのモデルページ](https://developers.openai.com/api/docs/models/gpt-5.6-luna) |

モデル比較表にキャッシュ書き込み料金が別途掲載されていない場合は、キャッシュなしの入力料金の1.25倍という公開ルールを使用します。Runfacetは現在の料金プロファイルの単価を用いて推計します。同梱の料金表では、長文コンテキストの閾値、12時間のキャッシュ書き込み、Batch、Flex、Fast、Priorityなどのサービスティアによるリクエスト単位の料金調整には対応していません。

推論トークンは出力トークンに含まれます。入力トークンは通常入力、キャッシュ入力、キャッシュ書き込みに分け、それぞれの単価を適用します。

単価が不明なモデルは推定費用の計算から除外します。

そのため、単価を確認できたトークンの割合が100%未満の場合、合計推定費用は部分的な合計です。画面には単価を確認できるモデルのみの推定であることを表示します。不明モデルは合計に含めません。

<a name="local-user-managed-profiles"></a>

## ユーザーが管理するローカルプロファイル

Web版ではローカルのJSON料金プロファイルを使用し、モデルの単価の変更や同梱の料金表へのリセットができます。現在の料金プロファイルは過去の使用量を含め、選択期間全体に適用します。無効なプロファイルで有効なプロファイルが置き換わることはありません。料金の変更と費用計算は端末内で完結します。
