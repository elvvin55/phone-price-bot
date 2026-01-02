import os
import re
import statistics
import asyncio
import html
import logging
from typing import List, Tuple, Optional

import requests
from bs4 import BeautifulSoup
from aiogram import Bot, Dispatcher, types
from aiogram.enums import ParseMode
from aiogram.filters import Command

logging.basicConfig(level=logging.INFO)

TELEGRAM_TOKEN = os.getenv("7612014580:AAHFDvz9I07K6-My__qJ9-OHPVwpvVJ_pss")

bot = Bot(token=TELEGRAM_TOKEN, parse_mode=ParseMode.HTML)
dp = Dispatcher()


# --------- Utils ----------
def normalize_price(text: str) -> Optional[float]:
# Extract numbers like "2 150 AZN", "2150", "2,150"
t = text.replace("\xa0", " ").replace(",", "")
m = re.search(r"(\d{2,6})", t)
if not m:
return None
return float(m.group(1))

def trim_outliers(prices: List[float], lower=0.10, upper=0.10) -> List[float]:
if len(prices) < 5:
return prices
prices_sorted = sorted(prices)
n = len(prices_sorted)
start = int(n * lower)
end = int(n * (1 - upper))
return prices_sorted[start:end] if end > start else prices_sorted

def parse_storage_adjustment(storage: str) -> float:
# Storage adjustment hint (optional, applied later)
s = storage.lower()
if "512" in s: return 1.18
if "256" in s: return 1.10
return 1.00

def condition_adjustment(cond: str) -> float:
c = cond.lower()
if "yeni" in c: return 1.05
if "kosmetik" in c: return 0.93
if "problem" in c: return 0.85
return 1.00

def confidence_score(sample: int, spread_ratio: float) -> int:
# spread_ratio = stdev/mean
base = 30 if sample < 10 else 60 if sample < 30 else 85
penalty = int(min(max(spread_ratio * 50, 0), 25)) # 0-25 penalty
return max(min(base - penalty, 99), 10)


# --------- Scrapers ----------
def build_tapaz_url(model: str) -> str:
# Simple mapping; for robust use, add more rules
m = model.lower().strip()
m = m.replace("apple ", "")
m = m.replace("iphone ", "iphone-")
# e.g. iPhone 15 Pro -> iphone-15-pro
m = re.sub(r"\s+", "-", m)
return f"https://tap.az/elanlar/telefonlar/{m}"

def scrape_tapaz(model: str) -> List[float]:
url = build_tapaz_url(model)
prices = []

try:
r = requests.get(url, timeout=12, headers={"User-Agent": "Mozilla/5.0"})
if r.status_code != 200:
return prices
soup = BeautifulSoup(r.text, "lxml")

# Cards may be under .products-i or similar; adjust if needed
for price_tag in soup.select(".products .products-i .products-i__price"):
p = normalize_price(price_tag.get_text(" ", strip=True))
if p: prices.append(p)

# Fallback: generic price selectors
if not prices:
for tag in soup.find_all(text=re.compile(r"\d{2,6}\s*AZN", re.I)):
p = normalize_price(tag)
if p: prices.append(p)
except Exception as e:
logging.warning(f"tap.az error: {e}")

return prices

def build_lalafo_url(model: str) -> str:
# Lalafo search query
q = re.sub(r"\s+", "%20", model.strip())
return f"https://lalafo.az/azerbaijan/elektronika/telefonlar?search={q}"

def scrape_lalafo(model: str) -> List[float]:
url = build_lalafo_url(model)
prices = []

try:
r = requests.get(url, timeout=12, headers={"User-Agent": "Mozilla/5.0"})
if r.status_code != 200:
return prices
soup = BeautifulSoup(r.text, "lxml")

# Lalafo price container examples:
for price_tag in soup.select("[class*='price'], [class*='Price']"):
p = normalize_price(price_tag.get_text(" ", strip=True))
if p: prices.append(p)

# Fallback text search
if not prices:
for tag in soup.find_all(text=re.compile(r"\d{2,6}\s*AZN", re.I)):
p = normalize_price(tag)
if p: prices.append(p)
except Exception as e:
logging.warning(f"lalafo error: {e}")

return prices


# --------- Aggregation ----------
def estimate_price(model: str, storage: str, condition: str, region: str) -> Tuple[Optional[float], Optional[float], Optional[float], int, str]:
prices = scrape_tapaz(model) + scrape_lalafo(model)

if not prices:
return None, None, None, 0, "Məlumat tapılmadı. Yazılışı dəqiqləşdir və ya başqa variant yoxla."

trimmed = trim_outliers(prices)
mean_val = statistics.mean(trimmed)
median_val = statistics.median(trimmed)

# Spread ratio
stdev_val = statistics.pstdev(trimmed) if len(trimmed) > 1 else 0.0
spread_ratio = (stdev_val / mean_val) if mean_val else 0.0

# Combine mean and median
base_estimate = (0.5 * median_val) + (0.5 * mean_val)

# Adjustments
est = base_estimate * parse_storage_adjustment(storage) * condition_adjustment(condition)

# Range (± stdev or ±8%)
delta = max(0.08 * est, stdev_val)
min_price = est - delta
max_price = est + delta

conf = confidence_score(len(trimmed), spread_ratio)

note = f"{storage}, {condition}, {region} bazarı, son məlumatlara əsasən."
return round(est), round(min_price), round(max_price), len(trimmed), note


# --------- Bot handlers ----------
@dp.message(Command("start"))
async def start_cmd(msg: types.Message):
await msg.answer(
"Salam! Mən Lux Phone üçün qiymət botuyam.\n"
"Model + yaddaş + vəziyyət + region yaz, ortalama qiyməti deyim.\n\n"
"Misal: iPhone 15 Pro 256GB yeni kimi Baki\n"
"Komanda: /qiymet <model> <yaddaş> <vəziyyət> <region>"
)

@dp.message(Command("qiymet"))
async def price_cmd(msg: types.Message):
text = msg.text.replace("/qiymet", "").strip()
if not text:
await msg.answer("Zəhmət olmasa belə yaz: /qiymet iPhone 15 Pro 256GB yeni kimi Baki")
return

# Simple parse: split parts; you can improve with NLP rules
parts = text.split()
# Heuristic: last token = region, one token for storage (contains GB), condition = rest words like 'yeni', 'kimi', 'normal', 'kosmetik'
region = parts[-1] if parts else "Baki"
storage_tokens = [p for p in parts if "GB" in p.upper()]
storage = storage_tokens[0] if storage_tokens else "128GB"

# Condition guess
cond_words = ["yeni", "kimi", "normal", "kosmetik", "problem"]
condition = "normal"
for w in cond_words:
if w in text.lower():
if "yeni" in text.lower() and "kimi" in text.lower():
condition = "yeni kimi"
else:
condition = w
break

# Model = everything except storage, condition words, region
model_tokens = []
for p in parts:
if p == region: continue
if p in storage_tokens: continue
if p.lower() in cond_words: continue
model_tokens.append(p)
model = " ".join(model_tokens).strip()
if not model:
await msg.answer("Model adı tapılmadı. Misal: iPhone 15 Pro 256GB yeni kimi Baki")
return

await msg.answer("Axtarış edilir, zəhmət olmasa gözləyin...")

try:
est, mn, mx, sample, note = estimate_price(model, storage, condition, region)
if est is None:
await msg.answer("Məlumat tapılmadı. Yazılışı dəqiqləşdir və ya başqa model yoxla.")
return

reply = (
f"📱 Model: <b>{html.escape(model)} {html.escape(storage)}</b>\n"
f"📍 Region: {html.escape(region)}\n"
f"⚙️ Vəziyyət: {html.escape(condition)}\n"
f"💰 Ortalama qiymət: <b>{est} AZN</b>\n"
f"🔎 Aralıq: {mn}–{mx} AZN\n"
f"🧩 Nümunə sayı: {sample}\n"
f"✅ Qeyd: {html.escape(note)}\n"
)
await msg.answer(reply)
except Exception as e:
logging.exception(e)
await msg.answer("Texniki problem oldu, bir azdan yenidən yoxlayın.")


async def main():
dp.run_polling(bot)

if __name__ == "__main__":
asyncio.run(main())
