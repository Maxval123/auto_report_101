import re
from datetime import datetime
from math import log10
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

APP_DIR = Path(__file__).resolve().parent if "__file__" in globals() else Path.cwd()
CSV_PATH = APP_DIR / "form101.csv"
BANK_ID = "Рег.н."
BANK = "Наименование банка"
DATE = "Дата"
RAW = "Исх. остаток (руб.)"
ADJUSTED = "Исх. остаток - корректировка (руб.)"
MARKET = "Рынок_ОБС_руб"
MONTH = "Месяц"
TOP = "Топ-банк"
BALANCES = {RAW: "Без корректировки", ADJUSTED: "С корректировкой"}
SBERBANK = "СБЕРБАНК РОССИИ"
TOP_BANKS = [
    "ЮНИКРЕДИТ БАНК",
    "ТБанк",
    "СОВКОМБАНК",
    SBERBANK,
    "РОССЕЛЬХОЗБАНК",
    "РАЙФФАЙЗЕНБАНК",
    "МОСКОВСКИЙ КРЕДИТНЫЙ БАНК",
    "ГАЗПРОМБАНК",
    "ВТБ",
    "БАНК ДОМ.РФ",
    "АЛЬФА-БАНК",
]
ALIASES = {
    "БАНК ВТБ": "ВТБ",
    "СБЕРБАНК": SBERBANK,
    "ТИНЬКОФФ БАНК": "ТБанк",
    "МКБ": "МОСКОВСКИЙ КРЕДИТНЫЙ БАНК",
    "РСХБ": "РОССЕЛЬХОЗБАНК",
    "ДОМ.РФ": "БАНК ДОМ.РФ",
}
TRILLION = 10**12
BILLION = 10**9
GRID_COLOR = "rgba(125, 143, 161, 0.22)"


def bank_key(name):
    name = re.sub(r"\b(?:ПАО|ОАО|ЗАО|АО|ООО|АКБ|КБ)\b", "", name.upper().replace("Ё", "Е"))
    return re.sub(r"[^А-ЯA-Z0-9]", "", name)


def rubles(value, decimals=2):
    return f"{value:,.{decimals}f}".replace(",", " ").replace(".", ",")


def compact_rubles(value):
    if pd.isna(value):
        return None
    if abs(value) >= TRILLION:
        return f"{rubles(value / TRILLION)} трлн ₽"
    billions = value / BILLION
    label = rubles(billions, 9).rstrip("0").rstrip(",") if 0 < abs(billions) < 0.01 else rubles(billions)
    return f"{label} млрд ₽"


def bank_label(name):
    return f"<b>{name}</b>" if name == SBERBANK else name


@st.cache_data
def load_data(path, file_version):
    # file_version входит в ключ кэша. Новый CSV перечитывается при следующем запуске страницы.
    data = pd.read_csv(path, encoding="utf-8-sig", dtype="string")
    data.columns = data.columns.str.strip()
    missing = [column for column in (BANK_ID, BANK, DATE, RAW) if column not in data]
    if missing:
        raise ValueError("Не найдены обязательные столбцы: " + ", ".join(missing))

    date_text = data[DATE].str.strip()
    iso = date_text.str.match(r"^\d{4}-\d{2}-\d{2}", na=False)
    dates = pd.to_datetime(date_text.where(iso), format="ISO8601", errors="coerce")
    other_dates = pd.to_datetime(
        date_text.where(~iso), format="mixed", dayfirst=True, errors="coerce"
    )
    data[DATE] = dates.fillna(other_dates)
    if data.empty or data[DATE].isna().any():
        raise ValueError("CSV пуст или содержит некорректные даты. Сохраняйте даты в формате ГГГГ-ММ-ДД.")
    data[DATE] = data[DATE].dt.normalize()
    data[BANK_ID] = data[BANK_ID].str.strip().str.replace(r"\.0+$", "", regex=True)
    if data[BANK_ID].fillna("").eq("").any():
        raise ValueError("В CSV есть строки без регистрационного номера банка.")

    for column in (RAW, ADJUSTED, MARKET):
        if column not in data:
            data[column] = float("nan")
            continue
        values = data[column].str.replace(r"\s+", "", regex=True).str.replace(",", ".", regex=False)
        numbers = pd.to_numeric(values, errors="coerce")
        if (values.fillna("").ne("") & numbers.isna()).any():
            raise ValueError(f"В столбце «{column}» есть непустые значения, которые не удалось прочитать как суммы.")
        data[column] = numbers.astype(float)

    names = {bank_key(name): name for name in TOP_BANKS}
    names.update({bank_key(alias): name for alias, name in ALIASES.items()})
    data[TOP] = data[BANK].fillna("").map(lambda name: names.get(bank_key(name)))
    matched = data.dropna(subset=[TOP]).sort_values(DATE).drop_duplicates(BANK_ID, keep="last")
    bank_names = matched.set_index(BANK_ID)[TOP]

    # Показатель рынка повторяется после merge по дате. Берём одно значение на дату.
    market_by_date = data.groupby(DATE)[MARKET].agg(["first", "nunique"])
    conflicts = market_by_date.index[market_by_date["nunique"].gt(1)]
    market = market_by_date.loc[market_by_date["nunique"].eq(1), "first"].sort_index()

    data[MONTH] = data[DATE].dt.to_period("M")
    report_dates = data.groupby(MONTH)[DATE].max().sort_index()
    latest_rows = data.loc[data[DATE].eq(data[MONTH].map(report_dates))]
    groups = latest_rows.groupby([MONTH, BANK_ID])
    totals = groups[list(BALANCES)].sum(min_count=1)
    # Если исходный остаток есть, а корректировка в этой строке отсутствует,
    # итог с корректировкой по банку за месяц считаем неполным.
    incomplete = latest_rows[RAW].notna() & latest_rows[ADJUSTED].isna()
    incomplete_banks = incomplete.groupby([latest_rows[MONTH], latest_rows[BANK_ID]]).any()
    totals.loc[incomplete_banks, ADJUSTED] = float("nan")
    totals = totals.reset_index()
    totals[TOP] = totals[BANK_ID].map(bank_names)
    return totals, report_dates, market, conflicts


def month_filter(report_dates, key, default=None, label="Отчётный месяц"):
    months = list(reversed(report_dates.index))
    index = months.index(default) if default in months else 0
    return st.selectbox(
        label, months, index=index,
        format_func=lambda month: report_dates[month].strftime("%d.%m.%Y"), key=key,
    )


def show_market(market, conflicts):
    st.subheader("Динамика рынка ОБС")
    if len(conflicts):
        dates = ", ".join(date.strftime("%d.%m.%Y") for date in conflicts)
        st.warning(f"По датам {dates} в CSV несколько разных значений рынка. Эти даты пропущены.")
    if market.empty:
        st.info("Значения рынка пока отсутствуют.")
        return

    monthly = market.groupby(market.index.to_period("M")).last()
    latest_date = market.index[-1]
    latest_month = latest_date.to_period("M")
    latest = monthly.loc[latest_month]
    previous = monthly.get(latest_month - 1)
    change = (latest / previous - 1) if pd.notna(previous) and previous != 0 else None
    left, middle, right = st.columns(3)
    left.metric("Последняя дата рынка", latest_date.strftime("%d.%m.%Y"))
    middle.metric("Объём рынка", compact_rubles(latest))
    right.metric("К предыдущему месяцу", f"{change:+.2%}" if change is not None else "—")

    timeline = pd.period_range(monthly.index[0], latest_month, freq="M")
    values = monthly.reindex(timeline)
    fig = go.Figure(go.Scatter(
        x=timeline.to_timestamp(), y=values / TRILLION,
        mode="lines+markers", connectgaps=False, line=dict(color="#168980", width=3),
        marker=dict(
            size=[5] * (len(timeline) - 1) + [11],
            color=["#87c9c1"] * (len(timeline) - 1) + ["#168980"],
        ),
        customdata=[compact_rubles(value) for value in values],
        hovertemplate="Объём рынка · %{customdata}<extra></extra>",
    ))
    fig.update_layout(
        hovermode="x unified", height=310, margin=dict(t=18, b=18, l=16, r=18),
        xaxis=dict(tickformat="%m.%Y", hoverformat="%m.%Y", showgrid=False, nticks=10),
        yaxis=dict(title="трлн ₽", gridcolor=GRID_COLOR, zeroline=False, nticks=5),
    )
    st.plotly_chart(fig, width="stretch")


def show_bars(totals, report_dates):
    st.subheader("Остатки топ-банков")
    month = month_filter(report_dates, "bars_month")
    rows = totals.loc[totals[MONTH].eq(month)].dropna(subset=[TOP])
    banks = rows.groupby(TOP)[list(BALANCES)].sum(min_count=1).reindex(TOP_BANKS)
    banks = banks.dropna(how="all").sort_values(RAW, ascending=False)
    if banks.empty:
        st.info("За эту дату нет данных по банкам из списка.")
        return
    if banks[ADJUSTED].isna().any():
        st.caption("Столбцы с корректировкой показаны для банков с доступными данными.")

    amounts = banks / TRILLION
    minimum = amounts.min().min()
    can_use_log = minimum > 0
    log_scale = can_use_log and st.toggle(
        "Логарифмическая шкала", value=True,
        help="Логарифмическая шкала делает небольшие суммы заметнее.",
    )
    if not can_use_log:
        st.caption("Для нулевых или отрицательных остатков используется линейная шкала.")

    baseline = 0
    fig = go.Figure()
    axis_title = "трлн ₽"
    if log_scale:
        lower = log10(minimum) - 0.35
        upper = log10(amounts.max().max()) + 0.15
        baseline = 10**lower
        axis_title = "трлн ₽ (лог. шкала)"
        fig.update_yaxes(type="log", range=[lower, upper])

    bank_labels = [bank_label(name) for name in banks.index]
    for column, color, width in [(RAW, "#a8c5df", 0.72), (ADJUSTED, "#168980", 0.42)]:
        fig.add_bar(
            x=bank_labels, y=amounts[column] - baseline, base=baseline,
            name=BALANCES[column], width=width, marker_color=color,
            customdata=[compact_rubles(value) for value in banks[column]],
            hovertemplate=f"{BALANCES[column]} · %{{customdata}}<extra></extra>",
        )
    fig.update_layout(
        barmode="overlay", barcornerradius=5, hovermode="x unified", height=410,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0),
        margin=dict(t=24, b=16, l=16, r=18),
        xaxis=dict(tickangle=-25, automargin=True, showgrid=False),
        yaxis_title=axis_title, yaxis_gridcolor=GRID_COLOR,
    )
    st.plotly_chart(fig, width="stretch")


def show_shares(totals, report_dates, default_balance):
    st.subheader("Доли банков")
    balance = st.selectbox("Вид остатка", list(BALANCES), index=default_balance,
                           format_func=BALANCES.get, key="shares_balance")
    complete_months = [
        month for month, rows in totals.groupby(MONTH)
        if rows[balance].notna().all() and rows[balance].gt(0).any()
    ]
    default_month = max(complete_months, default=None)
    month = month_filter(report_dates, f"shares_month_{balance}", default_month)
    rows = totals.loc[totals[MONTH].eq(month)]
    if rows[balance].isna().any():
        st.info("За этот месяц есть банки без выбранного остатка. Доли появятся после обновления данных.")
        return
    if rows[balance].lt(0).any() or rows[balance].sum() <= 0:
        st.info("Круговая диаграмма требует неотрицательных остатков и положительной общей суммы.")
        return

    sectors = rows.groupby(rows[TOP].fillna("Прочие"))[balance].sum()
    sectors = sectors[sectors.gt(0)].sort_values(ascending=False)
    total = sectors.sum()
    labels = [
        f"{bank_label(name)}<br>{value / total:.1%}" if rank < 5 else ""
        for rank, (name, value) in enumerate(sectors.items())
    ]
    fig = go.Figure(go.Pie(
        labels=[bank_label(name) for name in sectors.index],
        values=sectors.to_list(), hole=0.62, sort=False,
        text=labels, textinfo="text", textposition="outside", automargin=True,
        customdata=[compact_rubles(value) for value in sectors],
        hovertemplate="%{label}<br>%{customdata}<br>%{percent:.1%}<extra></extra>",
        showlegend=False,
    ))
    fig.add_annotation(text=f"<b>{rubles(total / TRILLION)}</b><br>трлн ₽",
                       x=0.5, y=0.5, showarrow=False, font=dict(size=17))
    fig.update_layout(height=410, margin=dict(t=25, b=25, l=15, r=15))
    st.plotly_chart(fig, width="stretch")


def growth_color(value):
    if pd.isna(value):
        return ""
    strength = min(abs(value) / 0.20, 1)
    color = (85, 190, 145) if value >= 0 else (235, 113, 111)
    r, g, b = [round(248 + (channel - 248) * strength) for channel in color]
    return f"background-color: rgb({r}, {g}, {b}); color: #1b2732"


def show_growth(totals, report_dates, default_balance):
    st.subheader("Прирост к предыдущему месяцу")
    balance = st.selectbox("Вид остатка", list(BALANCES), index=default_balance,
                           format_func=BALANCES.get, key="growth_balance")
    end_month = month_filter(report_dates, "growth_end", label="Последний месяц в таблице")
    count = st.slider(
        "Периодов в таблице", min_value=1, max_value=6, value=4, key="growth_count",
        help="Включая выбранный последний месяц. Если история короче, показываются доступные периоды.",
    )
    months = pd.period_range(report_dates.index[0], end_month, freq="M")
    selected = totals.dropna(subset=[TOP])
    values = selected.groupby([TOP, MONTH])[balance].sum(min_count=1).unstack(MONTH)
    values = values.reindex(index=TOP_BANKS, columns=months)
    previous = values.shift(1, axis=1)
    growth = values.div(previous.where(previous.ne(0))).sub(1)
    growth = growth.reindex(columns=report_dates.loc[:end_month].index[-count:])
    growth.columns = growth.columns.strftime("%m.%Y")
    period_columns = growth.columns.to_list()
    table = growth.rename_axis("Банк").reset_index()
    styled = (
        table.style.format("{:+.1%}", subset=period_columns, na_rep="—")
        .map(growth_color, subset=period_columns)
        .map(lambda name: "font-weight: bold" if name == SBERBANK else "", subset=["Банк"])
    )
    st.dataframe(styled, width="stretch", height=430, hide_index=True)


def main():
    st.set_page_config(page_title="Форма 101", layout="wide")
    try:
        file_info = CSV_PATH.stat()
        totals, report_dates, market, conflicts = load_data(
            str(CSV_PATH), (file_info.st_mtime_ns, file_info.st_size)
        )
    except (OSError, ValueError) as error:
        st.error(f"Не удалось прочитать {CSV_PATH.name}. {error}")
        return

    st.title(f"Данные 101 формы по {report_dates.max():%d.%m.%Y}")
    updated = datetime.fromtimestamp(file_info.st_mtime).strftime("%d.%m.%Y в %H:%M")
    st.caption(f"Обновлено {updated}")

    matched_names = set(totals[TOP].dropna())
    unmatched = [name for name in TOP_BANKS if name not in matched_names]
    if unmatched:
        st.caption("Не найдены в списке банков CSV: " + ", ".join(unmatched) + ". Проверьте названия или ALIASES.")
    show_market(market, conflicts)
    st.divider()
    show_bars(totals, report_dates)
    st.divider()
    default_balance = int(totals[ADJUSTED].notna().any())
    left, right = st.columns(2)
    with left:
        show_shares(totals, report_dates, default_balance)
    with right:
        show_growth(totals, report_dates, default_balance)


if __name__ == "__main__":
    main()
