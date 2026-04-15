"""
Keepa API クライアント
Amazon.co.jp (domain=5) 専用ラッパー
"""

import json
import time
import logging
import requests
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

BASE_URL = "https://api.keepa.com"
DOMAIN_JP = 5  # Amazon.co.jp

# ── トークン管理 ──────────────────────────────────────────────────
TOKEN_REFILL_WAIT_SEC = 70       # トークン不足時の待機秒数
TOKEN_LOW_THRESHOLD = 100        # この値を下回ったら次リクエスト前に待機
RETRY_MAX = 5                    # 429 時の最大リトライ回数
RETRY_BACKOFF_BASE_SEC = 65      # リトライ待機の基本秒数

# ── 起動前トークンチェック ────────────────────────────────────────
TOKEN_STATE_FILE = Path.home() / ".keepa_token_state.json"
TOKEN_RECOVERY_RATE = 1.0        # トークン回復速度（個/分）Keepa Pro プラン
REQUIRED_TOKENS_FULL_SCAN = 300  # 起動に必要な最低トークン数（途中不足は自動待機で対応）


def _save_token_state(tokens_left: int) -> None:
    """現在のトークン数とタイムスタンプをファイルに保存（2ツール共有）"""
    try:
        TOKEN_STATE_FILE.write_text(
            json.dumps({"tokens_left": tokens_left, "timestamp": time.time()})
        )
    except Exception:
        pass


def estimate_tokens_left() -> int | None:
    """保存済みデータから現在の推定トークン数を計算"""
    if not TOKEN_STATE_FILE.exists():
        return None
    try:
        data = json.loads(TOKEN_STATE_FILE.read_text())
        elapsed_min = (time.time() - data["timestamp"]) / 60
        estimated = data["tokens_left"] + elapsed_min * TOKEN_RECOVERY_RATE
        return int(min(estimated, 9999))  # 上限キャップ
    except Exception:
        return None


def _wait_for_tokens(tokens_left: int | None) -> None:
    """残トークンが少ない場合は補充を待つ"""
    if tokens_left is not None and tokens_left < TOKEN_LOW_THRESHOLD:
        log.warning(
            f"残トークン {tokens_left} が閾値 {TOKEN_LOW_THRESHOLD} を下回りました。"
            f" {TOKEN_REFILL_WAIT_SEC} 秒待機します..."
        )
        time.sleep(TOKEN_REFILL_WAIT_SEC)


class KeepaClient:
    def __init__(self, api_key: str):
        self.api_key = api_key
        self.session = requests.Session()
        self.tokens_left: int | None = None

    def wait_until_ready(self, required: int = REQUIRED_TOKENS_FULL_SCAN) -> None:
        """
        トークンが十分貯まるまで待機してから実行する。
        初回実行など状態不明の場合はそのまま進む。
        """
        while True:
            estimated = estimate_tokens_left()
            if estimated is None:
                log.info("トークン残量不明（初回実行）。そのまま開始します。")
                return
            if estimated >= required:
                log.info(f"トークン推定残量 {estimated} ≧ 必要量 {required}。実行開始します。")
                return
            shortage = required - estimated
            wait_min = shortage / TOKEN_RECOVERY_RATE
            log.info(
                f"トークン不足: 推定 {estimated} / 必要 {required}。"
                f"約 {wait_min:.0f} 分後に再チェックします..."
            )
            time.sleep(min(wait_min * 60, 300))  # 最大5分ごとに再チェック

    def _request(self, method: str, url: str, **kwargs) -> dict[str, Any]:
        """
        HTTP リクエストを実行する。429 の場合は指数バックオフでリトライ。
        レスポンスの tokensLeft を記録し、不足時は自動待機する。
        """
        for attempt in range(1, RETRY_MAX + 1):
            try:
                resp = self.session.request(method, url, **kwargs)

                if resp.status_code == 429:
                    wait = RETRY_BACKOFF_BASE_SEC * attempt
                    log.warning(
                        f"429 Too Many Requests (試行 {attempt}/{RETRY_MAX})。"
                        f" {wait} 秒後にリトライします..."
                    )
                    time.sleep(wait)
                    continue

                resp.raise_for_status()
                data: dict = resp.json()

                # 残トークンを記録・保存
                self.tokens_left = data.get("tokensLeft")
                if self.tokens_left is not None:
                    log.info(f"  残トークン: {self.tokens_left}")
                    _save_token_state(self.tokens_left)
                _wait_for_tokens(self.tokens_left)

                return data

            except requests.exceptions.HTTPError as e:
                if attempt == RETRY_MAX:
                    raise
                log.warning(f"HTTPError: {e}。リトライ {attempt}/{RETRY_MAX}")
                time.sleep(RETRY_BACKOFF_BASE_SEC * attempt)

        raise RuntimeError("最大リトライ回数を超えました")

    # ──────────────────────────────────────────────
    # Product Finder
    # ──────────────────────────────────────────────
    def product_finder(self, query: dict, page: int = 0) -> dict[str, Any]:
        """
        Product Finder で条件に合う ASIN リストを取得する。

        コスト: 250トークン / リクエスト
        1ページ最大100件、最大100ページ（合計10,000件）
        """
        params = {
            "key": self.api_key,
            "domain": DOMAIN_JP,
            "page": page,
        }
        result = self._request("POST", f"{BASE_URL}/query", params=params, json=query, timeout=30)
        time.sleep(2.0)  # Product Finder はトークン消費大のため間隔を広めに取る
        return result

    # ──────────────────────────────────────────────
    # Product Details
    # ──────────────────────────────────────────────
    def get_products(
        self,
        asins: list[str],
        batch_size: int = 20,
        interval_sec: float = 3.0,
    ) -> list[dict]:
        """
        ASIN リストの商品詳細（価格履歴のみ）を取得する。

        トークン節約のため stats・offers は取得しない。
        現在価格は呼び出し元で csv トラックの末尾値から読み取る。

        Parameters
        ----------
        asins        : 取得対象 ASIN リスト
        batch_size   : 1リクエストあたりの ASIN 数（デフォルト20）
        interval_sec : バッチ間の待機秒数

        Keepa CSV インデックス (主要なもの):
          0  : AMAZON          Amazon 直販価格
          1  : MARKETPLACE_NEW  最安新品マーケットプレイス価格
          23 : COUNT_NEW        新品出品者数

        価格は円 × 100 で格納。-1 は「非出品 / データなし」。
        """
        all_products: list[dict] = []

        for i in range(0, len(asins), batch_size):
            batch = asins[i : i + batch_size]
            log.info(f"  商品詳細取得: {i + 1}〜{i + len(batch)} 件目 / 全{len(asins)}件")
            params = {
                "key": self.api_key,
                "domain": DOMAIN_JP,
                "asin": ",".join(batch),
                "history": 1,
                # stats・offers は省略してトークン消費を最小化
            }
            data = self._request("GET", f"{BASE_URL}/product", params=params, timeout=60)
            products = data.get("products") or []
            all_products.extend(products)
            time.sleep(interval_sec)

        return all_products
