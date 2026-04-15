#!/usr/bin/env python3
"""
廃盤日用品抽出ツール

抽出条件:
  ① Amazon が過去に販売していたが現在は販売していない
  ② 現在の最安値が Amazon の過去販売価格の 1.3 倍以上
  ③ 出品者数が 10 人以下
  ④ 特大容量の商品

使い方:
  cp .env.example .env
  # .env に KEEPA_API_KEY を記入
  python main.py
"""

import os
import csv
import sys
import time
import random
import logging
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

from keepa_client import KeepaClient
from notifier import send_gmail_notification

load_dotenv()

# ── ログ設定 ─────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

# ── 設定 ─────────────────────────────────────────────────────────
API_KEY = os.environ.get("KEEPA_API_KEY", "")
if not API_KEY:
    sys.exit("エラー: KEEPA_API_KEY が未設定です。.env ファイルを確認してください。")

# Gmail 通知設定（未設定の場合は通知スキップ）
GMAIL_SENDER       = os.environ.get("GMAIL_SENDER", "")
GMAIL_APP_PASSWORD = os.environ.get("GMAIL_APP_PASSWORD", "")
GMAIL_RECIPIENT    = os.environ.get("GMAIL_RECIPIENT", "")

PRICE_RATIO_THRESHOLD = 1.2        # 現在最安値 ÷ Amazon最終価格の閾値
MAX_PRICE_RATIO = 5.0              # 価格倍率の上限（データ誤り除外）
MIN_AMAZON_PRICE = 500             # Amazon最終販売価格の下限（円）← 緩和
MAX_AMAZON_PRICE = 10000           # Amazon最終販売価格の上限（円）
MAX_LAST_SOLD_YEARS = 5            # Amazon最終販売日から何年以内か ← 緩和
MAX_SELLER_COUNT = 20              # 新品出品者数の上限
ENABLE_LARGE_CAPACITY_FILTER = False
MAX_FINDER_PAGES = 5               # 1ページ=100件 × 5ページ = 500件
MIN_MONTHLY_SALES = 10             # 月間推定販売数の下限 ← 緩和
RELEASE_YEARS = 5                  # 発売から何年以内か（例: 5年以内）

# 特大容量を示すキーワード（タイトルに含まれるか確認）
LARGE_CAPACITY_KEYWORDS = [
    "大容量", "特大", "業務用", "お徳用", "まとめ買い",
    "詰め替え大", "大型", "ビッグ", "XXL", "特大サイズ",
    "大袋", "業務サイズ", "徳用", "ファミリーサイズ",
]

# 対象カテゴリ（日用品・リピート品に絞る）
DAILY_GOODS_CATEGORY_IDS = [
    3828871,       # ドラッグストア
    10667916051,   # 日用品・雑貨・文房具
    57234051,      # ホーム&キッチン
    170299011,     # ビューティー
    2277724051,    # ペット用品
    2015186051,    # 食品・飲料・お酒
]

# Keepa CSV インデックス
IDX_AMAZON = 0       # Amazon 直販価格
IDX_NEW = 1          # 最安新品マーケットプレイス価格
IDX_COUNT_NEW = 23   # 新品出品者数
IDX_SALES_RANK = 3   # 売れ筋ランキング（BSR）

# Keepa 時刻のオフセット（Unix エポックから 2011-01-01 00:00 UTC までの分数）
KEEPA_EPOCH_OFFSET_MIN = 21564000

OUTPUT_FILE = Path(f"discontinued_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv")

CSV_FIELDS = [
    "ASIN",
    "タイトル",
    "Amazon最終販売価格(円)",
    "現在最安値(円)",
    "価格倍率",
    "出品者数",
    "月間推定販売数",
    "発売日",
    "Amazon最終販売日",
    "商品URL",
]


# ── ユーティリティ ────────────────────────────────────────────────

def keepa_minutes_to_date(keepa_min: int) -> str:
    """Keepa 時刻（2011年起点の分）を YYYY-MM-DD 文字列に変換"""
    unix_sec = (keepa_min + KEEPA_EPOCH_OFFSET_MIN) * 60
    dt = datetime.fromtimestamp(unix_sec, tz=timezone.utc)
    return dt.strftime("%Y-%m-%d")


def safe_get(arr: list, idx: int, default: int = -1) -> int:
    """リストの範囲外アクセスを防ぐヘルパー"""
    if arr and idx < len(arr):
        return arr[idx]
    return default


def keepa_to_jpy(keepa_price: int) -> float:
    """Keepa 価格を円に変換（JPYドメインは円単位でそのまま返す）"""
    return float(keepa_price)


def last_valid_price_and_date(csv_track: list) -> tuple[int | None, str | None]:
    """
    価格履歴 [time0, price0, time1, price1, ...] から
    最後の有効価格（!= -1）とその日付を返す。
    """
    if not csv_track:
        return None, None
    last_price: int | None = None
    last_date: str | None = None
    for i in range(0, len(csv_track) - 1, 2):
        t, p = csv_track[i], csv_track[i + 1]
        if p != -1:
            last_price = p
            last_date = keepa_minutes_to_date(t)
    return last_price, last_date


def current_csv_value(csv_track: list) -> int:
    """
    価格履歴の最新値（末尾の price）を返す。
    stats を取得しない場合の現在価格取得に使用。
    履歴なし・空の場合は -1 を返す。
    """
    if not csv_track or len(csv_track) < 2:
        return -1
    return csv_track[-1]  # [time0, price0, ..., timeN, priceN] の priceN


def is_large_capacity(title: str) -> bool:
    """タイトルに特大容量キーワードが含まれるか判定"""
    return any(kw in title for kw in LARGE_CAPACITY_KEYWORDS)


def estimate_monthly_sales(bsr: int) -> int:
    """BSR（売れ筋ランキング）から月間推定販売数を算出"""
    if bsr <= 0:
        return 0
    import math
    return max(1, int(10000 / math.sqrt(bsr)))


def get_release_date(product: dict) -> str | None:
    """Keepa 商品データから発売日を取得（YYYY-MM-DD 形式）"""
    release_ts = product.get("releaseDate")  # Unix秒
    if release_ts and release_ts > 0:
        from datetime import timezone
        dt = datetime.fromtimestamp(release_ts, tz=timezone.utc)
        return dt.strftime("%Y-%m-%d")
    return None


# ── フィルタリング ────────────────────────────────────────────────

def apply_filters(products: list[dict]) -> list[dict]:
    """
    取得した商品リストに対して条件①〜④を適用し、
    CSV 出力用の辞書リストを返す。
    """
    results = []
    for p in products:
        asin = p.get("asin", "")
        title = p.get("title") or ""
        csv_data: list = p.get("csv") or []

        def track(idx: int) -> list:
            return csv_data[idx] if len(csv_data) > idx and csv_data[idx] else []

        # ── 条件① Amazonが過去に販売していた ────────────────────────
        last_amazon_price, last_amazon_date = last_valid_price_and_date(track(IDX_AMAZON))
        if last_amazon_price is None:
            continue  # 一度もAmazonが販売していない

        # 現在はAmazonが販売していないことを確認（csv末尾値が -1）
        if current_csv_value(track(IDX_AMAZON)) != -1:
            continue  # 現在もAmazon販売中

        # ── 条件② Amazon最終価格 1,000円〜10,000円 ──────────────────
        amazon_price_jpy = keepa_to_jpy(last_amazon_price)
        if amazon_price_jpy < MIN_AMAZON_PRICE or amazon_price_jpy > MAX_AMAZON_PRICE:
            continue

        # ── 条件③ Amazon最終販売日が3年以内 ─────────────────────────
        if last_amazon_date:
            last_sold_year = int(last_amazon_date[:4])
            if datetime.now().year - last_sold_year > MAX_LAST_SOLD_YEARS:
                continue

        # ── 条件④ 現在最安値 ≧ Amazon最終価格 × 1.2 かつ ≦ 5倍 ────
        current_new_price = current_csv_value(track(IDX_NEW))
        if current_new_price == -1:
            continue

        ratio = current_new_price / last_amazon_price
        if ratio < PRICE_RATIO_THRESHOLD or ratio > MAX_PRICE_RATIO:
            continue

        # ── 条件③ 出品者数 ≦ 20 ─────────────────────────────────────
        seller_count = current_csv_value(track(IDX_COUNT_NEW))
        if seller_count == -1:
            seller_count = 0
        if seller_count > MAX_SELLER_COUNT:
            continue

        # ── 条件④ 特大容量キーワード ─────────────────────────────────
        if ENABLE_LARGE_CAPACITY_FILTER and not is_large_capacity(title):
            continue

        # ── 条件⑤ 月間推定販売数 ≧ 30 ──────────────────────────────
        bsr = current_csv_value(track(IDX_SALES_RANK))
        monthly_sales = estimate_monthly_sales(bsr) if bsr > 0 else 0
        if monthly_sales < MIN_MONTHLY_SALES:
            continue

        # ── 条件⑥ 発売から5年以内 ───────────────────────────────────
        release_date = get_release_date(p)
        if release_date:
            release_year = int(release_date[:4])
            if datetime.now().year - release_year > RELEASE_YEARS:
                continue

        results.append({
            "ASIN": asin,
            "タイトル": title,
            "Amazon最終販売価格(円)": keepa_to_jpy(last_amazon_price),
            "現在最安値(円)": keepa_to_jpy(current_new_price),
            "価格倍率": round(ratio, 2),
            "出品者数": seller_count,
            "月間推定販売数": monthly_sales,
            "発売日": release_date or "",
            "Amazon最終販売日": last_amazon_date or "",
            "商品URL": f"https://www.amazon.co.jp/dp/{asin}",
        })

    return results


# ── CSV 出力 ──────────────────────────────────────────────────────

def write_csv(rows: list[dict], path: Path) -> None:
    """UTF-8 BOM 付き CSV を書き出す（Excel で文字化けしない）"""
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    log.info(f"CSV 出力完了: {path.resolve()}")


# ── エントリポイント ──────────────────────────────────────────────

def main() -> None:
    client = KeepaClient(API_KEY)

    # ── トークン待機（不足時は自動で待って実行） ──────────────────
    client.wait_until_ready()

    # ── Step 1: Product Finder で候補 ASIN を収集 ─────────────────
    log.info("=== Step 1: Product Finder で候補 ASIN を収集 ===")

    finder_query: dict = {
        "current_AMAZON_lte": -1,              # Amazon が現在販売していない
        "current_AMAZON_gte": -1,              #   （-1 は「非出品」を示す固定値）
        "current_COUNT_NEW_lte": MAX_SELLER_COUNT,
        "current_COUNT_NEW_gte": 1,            # 少なくとも1人は出品中
    }
    if DAILY_GOODS_CATEGORY_IDS:               # 空リストのときはカテゴリ指定なし（全カテゴリ）
        finder_query["categories_include"] = DAILY_GOODS_CATEGORY_IDS

    # ランダムな開始ページから取得（毎回違う商品を調べるため）
    # 合計候補は3,200万件以上 → 最大100ページ（10,000件）の中からランダムに開始
    start_page = random.randint(0, 95)  # 5ページ分の余裕を持たせる
    log.info(f"開始ページ: {start_page + 1}（ランダム）")

    all_asins: list[str] = []
    page = start_page
    while True:
        result = client.product_finder(finder_query, page=page)
        asin_list: list[str] = result.get("asinList") or []
        total = result.get("totalResults", 0)

        if not asin_list:
            break

        all_asins.extend(asin_list)
        log.info(f"  ページ {page + 1}: {len(asin_list)} 件取得 / 合計候補 {total} 件")

        # 上限ページ数 or 最終ページで終了
        if len(asin_list) < 100 or page >= start_page + MAX_FINDER_PAGES - 1:
            break

        page += 1

    log.info(f"候補 ASIN 合計: {len(all_asins)} 件")
    if not all_asins:
        log.warning("候補商品が見つかりませんでした。カテゴリ ID を確認してください。")
        return

    # ── Step 2: 商品詳細取得 ──────────────────────────────────────
    log.info("=== Step 2: 商品詳細取得 ===")
    products = client.get_products(all_asins, batch_size=20, interval_sec=3.0)
    log.info(f"取得完了: {len(products)} 件")

    # ── Step 3: フィルタリング ────────────────────────────────────
    log.info("=== Step 3: 条件フィルタリング ===")
    matched = apply_filters(products)
    log.info(f"条件一致: {len(matched)} 件")

    # ── Step 4: CSV 出力 ──────────────────────────────────────────
    log.info("=== Step 4: CSV 出力 ===")
    if matched:
        matched.sort(key=lambda r: r["価格倍率"], reverse=True)
        write_csv(matched, OUTPUT_FILE)
        print(f"\n完了: {len(matched)} 件を {OUTPUT_FILE} に出力しました。")
    else:
        log.warning("条件を満たす商品はありませんでした。")
        print("\n完了: 該当商品なし（0件）")

    # ── Step 5: Gmail 通知（0件でも送信） ────────────────────────
    log.info("=== Step 5: Gmail 通知 ===")
    send_gmail_notification(
        sender=GMAIL_SENDER,
        app_password=GMAIL_APP_PASSWORD,
        recipient=GMAIL_RECIPIENT,
        tool_name="廃盤商品抽出ツール (amazon_tools)",
        total_count=len(matched),
        csv_filename=OUTPUT_FILE.name if matched else "該当なし",
        top_items=matched[:10],
        display_fields=[
            ("商品名",         "タイトル"),
            ("ASIN",          "ASIN"),
            ("Amazon最終価格", "Amazon最終販売価格(円)"),
            ("現在最安値",     "現在最安値(円)"),
            ("価格倍率",       "価格倍率"),
        ],
    )


if __name__ == "__main__":
    main()
