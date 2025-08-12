from __future__ import annotations

import argparse
import random
import time
from dataclasses import dataclass
from typing import Iterable, List, Optional
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import pprint


BASE_URL = "https://habr.com"
LIST_URL = "https://habr.com/ru/all/"

# Определяем список ключевых слов
KEYWORDS: List[str] = ["дизайн", "фото", "web", "python"]


# Набор реалистичных User-Agent'ов (актуальные десктопные браузеры)
USER_AGENTS: List[str] = [
    # Chrome (Mac)
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_6) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    # Chrome (Windows)
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    # Firefox (Mac)
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.6; rv:128.0) Gecko/20100101 Firefox/128.0",
    # Firefox (Windows)
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0",
    # Safari (Mac)
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_6) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15",
]


@dataclass
class ArticlePreview:
    date_iso: str
    title: str
    url: str
    preview_text: str


def build_session() -> requests.Session:
    session = requests.Session()

    # Пул соединений и ретраи на временные ошибки, включая 429/5xx
    retry = Retry(
        total=5,
        read=5,
        connect=3,
        backoff_factor=0.6,  # экспоненциальная задержка с джиттером ниже
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("HEAD", "GET"),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=10, pool_maxsize=10)
    session.mount("http://", adapter)
    session.mount("https://", adapter)

    # Случайный User-Agent для сессии (не менять на каждый запрос без надобности)
    user_agent = random.choice(USER_AGENTS)
    session.headers.update(
        {
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            "Accept-Encoding": "gzip, deflate, br",
            "Connection": "keep-alive",
            "Upgrade-Insecure-Requests": "1",
            "DNT": "1",
            # Referer будем проставлять точечно для статей
        }
    )

    return session


def human_delay(min_seconds: float = 0.7, max_seconds: float = 1.6) -> None:
    time.sleep(random.uniform(min_seconds, max_seconds))


def fetch_html(session: requests.Session, url: str, *, referer: Optional[str] = None, timeout: int = 20) -> str:
    headers = {}
    if referer:
        headers["Referer"] = referer

    response = session.get(url, headers=headers, timeout=timeout)
    response.raise_for_status()
    return response.text


def parse_list_page(html: str) -> List[ArticlePreview]:
    soup = BeautifulSoup(html, "lxml")

    # Карточки статей. Разметка Хабра меняется, поэтому используем несколько стратегий.
    candidates: List = []
    candidates.extend(soup.select("article.tm-articles-list__item"))
    candidates.extend(soup.select("article.tm-article-snippet"))
    if not candidates:
        candidates = soup.find_all("article")

    results: List[ArticlePreview] = []

    def is_article_href(href: str) -> bool:
        if not href:
            return False
        # Явно исключаем профили пользователей, компании и т.п.
        if any(part in href for part in ["/users/", "/company/", "/companies/", "/hub/", "/hubs/"]):
            return False
        # Ищем известные паттерны статей/постов
        return (
            href.startswith("/ru/articles/")
            or href.startswith("/ru/post/")
            or href.startswith("/ru/news/")
            or href.startswith("/en/articles/")
            or href.startswith("/en/post/")
            or href.startswith("/en/news/")
        )

    for article in candidates:
        # Дата
        date_iso = ""
        time_tag = article.find("time")
        if time_tag and time_tag.has_attr("datetime"):
            date_iso = str(time_tag.get("datetime", "")).strip()

        # Заголовок и ссылка
        title_text = ""
        url_path = None

        # 1) Предпочтительно: ссылка заголовка карточки
        title_link = article.select_one(
            "a.tm-article-snippet__title-link, h2 a.tm-article-snippet__title-link, h2 a.tm-title__link"
        )
        if title_link and title_link.get("href"):
            url_path = title_link["href"].strip()
            title_text = title_link.get_text(strip=True)

        # 2) Если ссылка/заголовок не найдены — пробуем h2/h3 внутри карточки
        if not url_path:
            for a in article.select(
                "h1 a[href], h2 a[href], h3 a[href], a[href^='/ru/articles/'], a[href^='/ru/post/'], a[href^='/en/articles/'], a[href^='/en/post/']"
            ):
                href = a.get("href", "").strip()
                if is_article_href(href):
                    url_path = href
                    if not title_text:
                        title_text = a.get_text(strip=True)
                    break

        if not url_path:
            # 3) Фоллбек: перебираем все ссылки в карточке и берем первую, похожую на ссылку статьи
            for a in article.find_all("a", href=True):
                href = a["href"].strip()
                if is_article_href(href):
                    url_path = href
                    if not title_text:
                        title_text = a.get_text(strip=True)
                    break

        if not url_path:
            # Если не удалось извлечь ссылку — пропускаем
            continue

        full_url = urljoin(BASE_URL, url_path)

        # Preview-текст: берем содержимое основного блока превью, если он есть, иначе весь текст карточки
        preview_container = (
            article.select_one(".tm-article-body")
            or article.select_one(".article-formatted-body")
            or article.select_one(".tm-article-snippet__lead")
        )
        preview_text = (
            preview_container.get_text(" ", strip=True)
            if preview_container is not None
            else article.get_text(" ", strip=True)
        )

        results.append(
            ArticlePreview(
                date_iso=date_iso or "",
                title=title_text or "",
                url=full_url,
                preview_text=preview_text or "",
            )
        )

    return results


def matches_keywords(text: str, keywords: Iterable[str]) -> bool:
    if not text:
        return False
    text_lc = text.lower()
    for kw in keywords:
        if kw.lower() in text_lc:
            return True
    return False


def fetch_article_text(session: requests.Session, url: str) -> str:
    html = fetch_html(session, url, referer=LIST_URL)
    soup = BeautifulSoup(html, "lxml")

    # Предпочтительно контент в #post-content-body, далее — типичные контейнеры Хабра
    content = (
        soup.select_one("#post-content-body")
        or soup.select_one("article .tm-article-body")
        or soup.select_one(".tm-article-body")
        or soup.select_one(".article-formatted-body")
        or soup.find("article")
    )

    if content is None:
        return soup.get_text(" ", strip=True)

    # Удаляем скрипты/стили из текста
    for tag in content.select("script, style"):
        tag.decompose()

    return content.get_text(" ", strip=True)


def write_results_py(results: List[ArticlePreview], output_path: str) -> None:
    """Записывает результаты в файл как Python-список словарей для удобного импорта.

    Файл будет содержать переменную RESULTS = [ {"date": ..., "title": ..., "url": ...}, ... ]
    """
    records = [
        {"date": r.date_iso, "title": r.title, "url": r.url}
        for r in results
    ]
    data_literal = pprint.pformat(records, width=100, compact=False)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write("# -*- coding: utf-8 -*-\n")
        f.write("# Автогенерируемый файл со списком статей в формате Python-словарей\n")
        f.write("RESULTS = ")
        f.write(data_literal)
        f.write("\n")


def scrape(keywords: List[str], deep: bool, deep_limit: Optional[int]) -> List[ArticlePreview]:
    session = build_session()

    # Легкий прогрев cookies
    human_delay(0.5, 1.0)

    list_html = fetch_html(session, LIST_URL)
    previews = parse_list_page(list_html)

    # Фильтруем по preview
    matched_previews = [p for p in previews if matches_keywords(p.preview_text, keywords)]

    results: List[ArticlePreview] = []

    if not deep:
        results = matched_previews
    else:
        # Если deep, можно проверять полный текст; ограничим число статей для вежливости
        to_check = previews if deep_limit is None else previews[: deep_limit]
        for idx, p in enumerate(to_check, start=1):
            # маленькая человекоподобная задержка перед каждым запросом
            human_delay(0.8, 1.6)
            try:
                text = fetch_article_text(session, p.url)
            except requests.RequestException:
                continue

            if matches_keywords(text, keywords):
                results.append(p)

    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape Habr 'All' page and filter by keywords.")
    parser.add_argument(
        "--deep",
        action="store_true",
        help="Fetch each article page and search in full text (slower, more requests)",
    )
    parser.add_argument(
        "--deep-limit",
        type=int,
        default=None,
        help="Limit number of articles to open when using --deep",
    )
    parser.add_argument(
        "--keywords",
        nargs="*",
        default=None,
        help="Override default keywords (space-separated)",
    )
    parser.add_argument(
        "--output",
        type=str,
        default="results.py",
        help="Path to save results as Python list of dicts (default: results.py)",
    )

    args = parser.parse_args()

    kw = KEYWORDS if args.keywords is None else list(args.keywords)
    results = scrape(kw, deep=args.deep, deep_limit=args.deep_limit)

    # Консольный вывод
    for p in results:
        print(f"{p.date_iso} – {p.title} – {p.url}")

    # Сохранение в файл Python-словарей
    write_results_py(results, args.output)


if __name__ == "__main__":
    main()
