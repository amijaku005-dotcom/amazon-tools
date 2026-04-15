# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 概要

Keepa API を使って Amazon.co.jp で廃盤になった日用品カテゴリの商品を抽出し CSV に出力するツール。

抽出条件:
1. Amazon が過去に販売していたが現在は販売していない
2. 現在の最安値が Amazon の過去販売価格の 1.3 倍以上
3. 出品者数が 10 人以下
4. 特大容量キーワードを含む商品

## セットアップ・実行

```bash
pip install -r requirements.txt
cp .env.example .env
# .env に KEEPA_API_KEY を記入してから:
python main.py
```

出力ファイル: `discontinued_YYYYMMDD_HHMMSS.csv`（UTF-8 BOM 付き、Excel で直接開ける）

## ファイル構成

- `main.py` — エントリポイント。フィルタリングロジックと CSV 出力
- `keepa_client.py` — Keepa API ラッパー（Product Finder / 商品詳細取得）

## Keepa データ構造の重要事項

価格は **円 × 100** で格納。`-1` は「非出品 / データなし」。

`product["csv"]` の主要インデックス:
| インデックス | 内容 |
|---|---|
| 0 | AMAZON（Amazon 直販価格） |
| 1 | MARKETPLACE_NEW（最安新品価格） |
| 23 | COUNT_NEW（新品出品者数） |

`product["stats"]["current"]` は `csv` と同じインデックス体系で現在値を保持。

時刻は「2011-01-01 00:00 UTC からの経過分（Keepa 時刻）」で格納。変換式:  
`unix_sec = (keepa_minutes + 21564000) * 60`

## カスタマイズポイント（main.py）

| 変数 | 用途 |
|---|---|
| `PRICE_RATIO_THRESHOLD` | 価格倍率の閾値（デフォルト 1.3） |
| `MAX_SELLER_COUNT` | 最大出品者数（デフォルト 10） |
| `LARGE_CAPACITY_KEYWORDS` | 特大容量判定キーワード一覧 |
| `DAILY_GOODS_CATEGORY_IDS` | 対象カテゴリ ID（Keepa Category Lookup API で確認可） |

## Keepa API トークン消費

- Product Finder: 250 トークン / リクエスト（最大 100 件 × 最大 100 ページ）
- 商品詳細: バッチ 100 件ごとに複数トークン消費

## 注意事項

- Product Finder の `current_AMAZON_lte: -1` フィルタが期待通り動作しない場合は、そのフィルタを除去して `apply_filters()` 内の条件① のみで絞り込む。
- カテゴリ ID は Amazon の仕様変更で変わる場合がある。Keepa の `/category` エンドポイントで最新 ID を確認すること。
