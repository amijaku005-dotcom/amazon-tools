"""
Gmail 通知モジュール
smtplib のみ使用（追加パッケージ不要）。
"""

import smtplib
import logging
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from datetime import datetime

log = logging.getLogger(__name__)

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587


# ── HTML ビルダー ────────────────────────────────────────────────

def _esc(v: object) -> str:
    """HTML エスケープ"""
    return str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _build_html(
    tool_name: str,
    total_count: int,
    csv_filename: str,
    top_items: list[dict],
    display_fields: list[tuple[str, str]],
    run_time: str,
) -> str:
    """
    スマホ対応 HTML メール本文を生成する。

    Parameters
    ----------
    tool_name      : ツール名（件名・見出しに使用）
    total_count    : 全ヒット件数
    csv_filename   : 出力 CSV ファイル名
    top_items      : 上位商品リスト（最大10件）
    display_fields : [(表示ラベル, dict キー), ...] 表示するカラム定義
    run_time       : 実行日時文字列
    """

    # ── テーブルヘッダー ──────────────────────────────────────────
    th_cells = "".join(
        f'<th style="background:#232f3e;color:#fff;padding:10px 8px;'
        f'text-align:left;white-space:nowrap;font-size:13px;">{_esc(label)}</th>'
        for label, _ in display_fields
    )

    # ── テーブル行 ────────────────────────────────────────────────
    rows_html = ""
    for i, item in enumerate(top_items[:10]):
        bg = "#fff" if i % 2 == 0 else "#f9f9f9"
        td_cells = "".join(
            f'<td style="padding:10px 8px;border-bottom:1px solid #eee;'
            f'font-size:13px;vertical-align:top;">{_esc(item.get(key, ""))}</td>'
            for _, key in display_fields
        )
        rows_html += (
            f'<tr style="background:{bg};">'
            f'<td style="padding:8px;border-bottom:1px solid #eee;'
            f'font-size:12px;color:#888;text-align:center;">{i+1}</td>'
            f'{td_cells}</tr>'
        )

    # ── 件数バッジの色 ────────────────────────────────────────────
    badge_color = "#28a745" if total_count > 0 else "#dc3545"

    return f"""<!DOCTYPE html>
<html lang="ja">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width,initial-scale=1.0">
  <title>{_esc(tool_name)} 完了通知</title>
</head>
<body style="margin:0;padding:0;background:#f0f2f5;font-family:'Helvetica Neue',Arial,'Hiragino Kaku Gothic ProN',sans-serif;">
  <div style="max-width:640px;margin:20px auto;background:#fff;border-radius:8px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.1);">

    <!-- ヘッダー -->
    <div style="background:#232f3e;padding:20px 24px;">
      <p style="margin:0;color:#ff9900;font-size:12px;letter-spacing:1px;">AMAZON RESELL TOOLS</p>
      <h1 style="margin:6px 0 0;color:#fff;font-size:20px;font-weight:bold;">
        {_esc(tool_name)} 完了
      </h1>
      <p style="margin:4px 0 0;color:#aaa;font-size:12px;">{_esc(run_time)}</p>
    </div>

    <!-- サマリー -->
    <div style="padding:20px 24px;border-bottom:1px solid #eee;">
      <table style="width:100%;border-collapse:collapse;">
        <tr>
          <td style="padding:0;">
            <p style="margin:0;font-size:14px;color:#555;">検出件数</p>
            <p style="margin:4px 0 0;font-size:36px;font-weight:bold;color:{badge_color};">
              {total_count} <span style="font-size:16px;font-weight:normal;">件</span>
            </p>
          </td>
          <td style="padding:0;text-align:right;vertical-align:bottom;">
            <span style="background:#f0f2f5;border-radius:4px;padding:6px 12px;font-size:12px;color:#555;">
              📄 {_esc(csv_filename)}
            </span>
          </td>
        </tr>
      </table>
    </div>

    <!-- 上位10件 -->
    <div style="padding:20px 24px;">
      <h2 style="margin:0 0 12px;font-size:16px;color:#232f3e;border-left:4px solid #ff9900;padding-left:10px;">
        利益率 上位 {min(len(top_items), 10)} 件
      </h2>

      <!-- スクロール可能なテーブルラッパー（スマホ対応） -->
      <div style="overflow-x:auto;-webkit-overflow-scrolling:touch;">
        <table style="width:100%;border-collapse:collapse;min-width:480px;">
          <thead>
            <tr>
              <th style="background:#232f3e;color:#fff;padding:10px 8px;
                         text-align:center;font-size:13px;width:32px;">#</th>
              {th_cells}
            </tr>
          </thead>
          <tbody>
            {rows_html if rows_html else
             '<tr><td colspan="99" style="padding:20px;text-align:center;color:#999;">該当商品なし</td></tr>'}
          </tbody>
        </table>
      </div>
    </div>

    <!-- フッター -->
    <div style="background:#f0f2f5;padding:14px 24px;text-align:center;">
      <p style="margin:0;font-size:11px;color:#999;">
        このメールは Amazon Resell Tools により自動送信されました
      </p>
    </div>

  </div>
</body>
</html>"""


def _build_plain(
    tool_name: str,
    total_count: int,
    csv_filename: str,
    top_items: list[dict],
    display_fields: list[tuple[str, str]],
    run_time: str,
) -> str:
    """プレーンテキスト版（HTML 非対応クライアント向けフォールバック）"""
    lines = [
        f"【{tool_name}】実行完了通知",
        f"実行日時: {run_time}",
        f"検出件数: {total_count} 件",
        f"CSVファイル: {csv_filename}",
        "",
        f"▼ 利益率 上位{min(len(top_items), 10)}件",
        "-" * 60,
    ]
    for i, item in enumerate(top_items[:10], 1):
        lines.append(f"\n[{i}]")
        for label, key in display_fields:
            lines.append(f"  {label}: {item.get(key, '')}")
    lines += ["", "-" * 60, "このメールは自動送信されました。"]
    return "\n".join(lines)


# ── 送信関数 ────────────────────────────────────────────────────

def send_gmail_notification(
    sender: str,
    app_password: str,
    recipient: str,
    tool_name: str,
    total_count: int,
    csv_filename: str,
    top_items: list[dict],
    display_fields: list[tuple[str, str]],
) -> bool:
    """
    Gmail でツール実行完了を通知する。

    Parameters
    ----------
    sender        : 送信元 Gmail アドレス
    app_password  : Gmail アプリパスワード（スペース含む16文字でも可）
    recipient     : 送信先アドレス
    tool_name     : メール件名に使うツール名
    total_count   : 全ヒット件数
    csv_filename  : 出力 CSV ファイル名
    top_items     : 上位商品リスト（利益率ソート済みを想定）
    display_fields: [(表示ラベル, dict キー), ...] メールに表示するカラム

    Returns
    -------
    bool : 送信成功なら True
    """
    if not sender or not app_password or not recipient:
        log.warning("Gmail 認証情報が未設定のため通知をスキップします。")
        return False

    run_time = datetime.now().strftime("%Y年%m月%d日 %H:%M")
    subject  = f"【{tool_name}】{total_count}件の候補商品が見つかりました ({run_time})"

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"]    = sender
    msg["To"]      = recipient

    plain = _build_plain(tool_name, total_count, csv_filename, top_items, display_fields, run_time)
    html  = _build_html(tool_name, total_count, csv_filename, top_items, display_fields, run_time)

    msg.attach(MIMEText(plain, "plain", "utf-8"))
    msg.attach(MIMEText(html,  "html",  "utf-8"))

    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as smtp:
            smtp.ehlo()
            smtp.starttls()
            smtp.ehlo()
            smtp.login(sender, app_password.replace(" ", ""))  # スペース除去
            smtp.sendmail(sender, recipient, msg.as_string())
        log.info(f"Gmail 通知送信完了 → {recipient}")
        return True
    except smtplib.SMTPAuthenticationError:
        log.error("Gmail 認証エラー: アプリパスワードを確認してください。")
    except smtplib.SMTPException as e:
        log.error(f"Gmail 送信エラー: {e}")
    except Exception as e:
        log.error(f"通知送信中に予期しないエラー: {e}")
    return False
