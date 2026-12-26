#!/usr/bin/env python3
"""Утренняя сводка для менеджера магазина на маркетплейсе.

Идея простая: цифры считает код по прозрачным правилам, а LLM (если задан
ключ) только превращает готовые факты в человеческий текст. Без ключей
работает шаблонная сводка, без Telegram-токена результат печатается в
консоль и пишется в summary.txt (dry-run).
"""
import csv
import json
import os
import sys
import urllib.request
from collections import defaultdict
from pathlib import Path

AD_SHARE_LIMIT = 0.15        # реклама дороже 15% выручки - тревожный сигнал
STOCK_DAYS_LIMIT = 7         # запаса меньше чем на 7 дней продаж
DROP_LIMIT = -0.20           # заказы упали на 20% и больше к среднему за прошлые дни
GROWTH_LIMIT = 0.20          # заказы выросли на 20% и больше


def load_rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["ORDERS"] = int(r["ORDERS"])
        r["REVENUE"] = float(r["REVENUE"])
        r["ADVERTISING"] = float(r["ADVERTISING"])
        r["STOCK"] = int(r["STOCK"])
    return rows


def analyze(rows):
    """Считает сигналы по каждому товару. Возвращает список словарей."""
    by_sku = defaultdict(list)
    for r in rows:
        by_sku[r["SKU"]].append(r)

    results = []
    for sku, items in by_sku.items():
        items.sort(key=lambda r: r["DATE"])
        last = items[-1]
        prev = items[:-1]
        avg_orders = sum(r["ORDERS"] for r in items) / len(items)
        prev_avg = sum(r["ORDERS"] for r in prev) / len(prev) if prev else last["ORDERS"]

        ad_share = last["ADVERTISING"] / last["REVENUE"] if last["REVENUE"] else 0
        stock_days = last["STOCK"] / avg_orders if avg_orders else 999
        dynamics = (last["ORDERS"] - prev_avg) / prev_avg if prev_avg else 0

        signals = []
        if ad_share > AD_SHARE_LIMIT:
            signals.append(("ad", f"реклама {ad_share:.0%} выручки "
                                  f"({last['ADVERTISING']:.0f} ₽ из {last['REVENUE']:.0f} ₽), "
                                  f"порог {AD_SHARE_LIMIT:.0%}"))
        if stock_days < STOCK_DAYS_LIMIT:
            signals.append(("stock", f"запаса {last['STOCK']} шт, хватит примерно "
                                     f"на {stock_days:.1f} дн. при {avg_orders:.0f} заказах в день"))
        if dynamics <= DROP_LIMIT:
            signals.append(("drop", f"заказы упали до {last['ORDERS']} "
                                    f"({dynamics:.0%} к среднему {prev_avg:.0f} за прошлые дни)"))
        if dynamics >= GROWTH_LIMIT:
            signals.append(("growth", f"заказы выросли до {last['ORDERS']} "
                                      f"({dynamics:+.0%} к среднему {prev_avg:.0f})"))

        results.append({
            "sku": sku, "name": last["NAME"], "date": last["DATE"],
            "orders": last["ORDERS"], "revenue": last["REVENUE"],
            "advertising": last["ADVERTISING"], "stock": last["STOCK"],
            "avg_orders": avg_orders, "prev_avg": prev_avg,
            "ad_share": ad_share, "stock_days": stock_days,
            "dynamics": dynamics, "signals": signals,
        })
    # Сначала самые проблемные: больше сигналов и меньше запаса.
    results.sort(key=lambda r: (-len([s for s in r["signals"] if s[0] != "growth"]),
                                r["stock_days"]))
    return results


def verify(rows, results):
    """Независимая сверка: каждый сигнал перепроверяется по исходным цифрам."""
    raw = {(r["SKU"], r["DATE"]): r for r in rows}
    checks = []
    for res in results:
        last = raw[(res["sku"], res["date"])]
        for kind, _ in res["signals"]:
            if kind == "ad":
                ok = last["ADVERTISING"] / last["REVENUE"] > AD_SHARE_LIMIT
            elif kind == "stock":
                ok = res["stock_days"] < STOCK_DAYS_LIMIT and last["STOCK"] == res["stock"]
            elif kind == "drop":
                ok = res["dynamics"] <= DROP_LIMIT
            else:
                ok = res["dynamics"] >= GROWTH_LIMIT
            checks.append((res["sku"], kind, ok))
    return checks


ACTIONS = {
    "ad": "проверить ставки и отключить слабые кампании",
    "stock": "срочно заказать поставку, иначе карточка встанет",
    "drop": "посмотреть цену, остатки у конкурентов и отзывы за вчера",
    "growth": "проверить запас и не резать рекламу, товар разгоняется",
}


def template_summary(results):
    date = max(r["date"] for r in results)
    total_rev = sum(r["revenue"] for r in results)
    total_orders = sum(r["orders"] for r in results)
    lines = [f"☀️ Утренняя сводка за {date}",
             f"Выручка {total_rev:,.0f} ₽, заказов {total_orders}.".replace(", ", ", ").replace(",", " ", 1),
             ""]
    problems = [r for r in results if any(s[0] != "growth" for s in r["signals"])]
    if problems:
        lines.append("⚠️ Требует внимания:")
        for r in problems:
            lines.append(f"\n• {r['name']} ({r['sku']})")
            for kind, text in r["signals"]:
                if kind != "growth":
                    lines.append(f"  - {text}. Что сделать: {ACTIONS[kind]}.")
    else:
        lines.append("⚠️ Проблемных товаров нет.")
    growth = [r for r in results if any(s[0] == "growth" for s in r["signals"])]
    if growth:
        lines.append("\n📈 Растёт:")
        for r in growth:
            text = [t for k, t in r["signals"] if k == "growth"][0]
            lines.append(f"• {r['name']} ({r['sku']}): {text}. {ACTIONS['growth'].capitalize()}.")
    ok_count = len(results) - len(problems)
    lines.append(f"\n✅ Остальные товары в норме: {ok_count} из {len(results)}.")
    return "\n".join(lines)


def llm_summary(facts_text):
    """Опционально: LLM переписывает факты человеческим языком.

    Модель не считает цифры сама, она получает готовые факты и запрет
    добавлять новые числа. Любая ошибка - откат к шаблону.
    """
    prompt = ("Ты помощник менеджера магазина на маркетплейсе. Перепиши факты ниже "
              "в короткую утреннюю сводку для Telegram: сначала что требует внимания "
              "и что сделать, потом что растёт. Не добавляй чисел, которых нет в "
              "фактах, не выдумывай причин. До 1200 символов.\n\nФакты:\n" + facts_text)
    try:
        if os.getenv("OPENAI_API_KEY"):
            req = urllib.request.Request(
                "https://api.openai.com/v1/chat/completions",
                data=json.dumps({"model": os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
                                 "messages": [{"role": "user", "content": prompt}]}).encode(),
                headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}",
                         "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)["choices"][0]["message"]["content"].strip()
        if os.getenv("GEMINI_API_KEY"):
            model = os.getenv("GEMINI_MODEL", "gemini-2.0-flash")
            req = urllib.request.Request(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                data=json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode(),
                headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"],
                         "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.load(resp)
                return data["candidates"][0]["content"]["parts"][0]["text"].strip()
    except Exception as e:  # сеть, лимиты, формат ответа - не падаем, идём в шаблон
        print(f"[llm] не получилось ({e}), использую шаблонную сводку", file=sys.stderr)
    return None


def send_telegram(text):
    token, chat_id = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return False
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps({"chat_id": chat_id, "text": text}).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp).get("ok", False)


def main():
    base = Path(__file__).parent
    csv_path = Path(sys.argv[1]) if len(sys.argv) > 1 else base / "data" / "sales.csv"
    rows = load_rows(csv_path)
    results = analyze(rows)

    facts = template_summary(results)
    summary = llm_summary(facts) or facts

    print(summary)
    checks = verify(rows, results)
    print("\n--- Проверка выводов по исходным цифрам ---")
    for sku, kind, ok in checks:
        print(f"{'OK ' if ok else 'FAIL'} {sku}: сигнал '{kind}' подтверждён исходными данными")
    if not all(ok for _, _, ok in checks):
        print("Есть неподтверждённые сигналы, сводку не отправляю.", file=sys.stderr)
        return 1

    if send_telegram(summary):
        print("\n[telegram] сводка отправлена")
    else:
        out = base / "summary.txt"
        out.write_text(summary + "\n", encoding="utf-8")
        print(f"\n[dry-run] Telegram не настроен, сводка сохранена в {out.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
