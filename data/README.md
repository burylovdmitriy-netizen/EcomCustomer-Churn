# Каталог данных

Содержимое **не коммитится** в git (см. `.gitignore`) — все файлы воспроизводятся скриптами.

| Папка | Что внутри | Как получить |
|---|---|---|
| `raw/` | `data.csv` — исходный Online Retail (541 909 строк) | `.\scripts\download_data.ps1` |
| `processed/` | промежуточные выгрузки ETL (parquet/csv для отладки) | создаётся кодом `src/data` |
| `samples/` | маленькие срезы для тестов (`invoices_sample.csv`, `book_page.html`) | формируются один раз вручную из `raw/` |
| `scraped/` | `books_catalog.csv` — результат скрапинга каталога | `python -m src.scraping.catalog_scraper` |

## Важно про кодировку

`data.csv` сохранён в `ISO-8859-1` (latin-1), не в UTF-8. Любое чтение:

```python
pd.read_csv("data/raw/data.csv", encoding="ISO-8859-1")
```

## Что подготовить для тестов (один раз)

```powershell
# 1. сэмпл для unit-тестов (первые 5 000 строк + заголовок)
Get-Content data\raw\data.csv -TotalCount 5001 -Encoding Byte | Set-Content data\samples\invoices_sample.csv -Encoding Byte
# 2. HTML-страница товара для теста парсера
Invoke-WebRequest -Uri "https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html" -OutFile data\samples\book_page.html
```

Эти два файла можно коммитить (они маленькие и не содержат персональных данных) —
для этого уберите `data/samples/*` из `.gitignore`.

## Лицензия данных

UCI Machine Learning Repository, «Online Retail» (2015) — public domain / CC0.
Внешний каталог `books.toscrape.com` — учебная песочница, предназначенная для тренировки скрапинга.
