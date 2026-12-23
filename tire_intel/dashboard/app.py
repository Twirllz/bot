"""Streamlit dashboard for tire price intelligence.

Run:
    streamlit run tire_intel/dashboard/app.py

The dashboard reads the same database configured by TIRE_DATABASE_URL.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pandas as pd
import streamlit as st
from sqlalchemy import desc, distinct, func, select

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tire_intel.config import get_settings  # noqa: E402
from tire_intel.db.engine import get_session_factory, init_db  # noqa: E402
from tire_intel.db.schema import PriceRecord, Product, Seller  # noqa: E402
from tire_intel.services.price_intelligence import (  # noqa: E402
    compare_sellers,
    detect_anomalies,
    market_summary,
    price_history,
)
from tire_intel.services.reports import build_daily_report  # noqa: E402


st.set_page_config(page_title="Tire Price Intelligence", layout="wide")
st.title("Tire Price Intelligence")
st.caption("Prices are shown only when extracted from a source message. Missing values remain Unknown.")

init_db()
session_factory = get_session_factory()
settings = get_settings()


def _money(amount_minor: int | None, currency: str) -> str:
    if amount_minor is None:
        return "Unknown"
    return f"{amount_minor / 100:,.0f} {currency}"


@st.cache_data(ttl=30)
def load_filters() -> dict:
    with session_factory() as session:
        brands = list(session.scalars(select(distinct(Product.brand)).order_by(Product.brand)))
        cities = list(
            session.scalars(
                select(distinct(Seller.location))
                .where(Seller.location != "Unknown")
                .order_by(Seller.location)
            )
        )
        dimensions = list(
            session.scalars(
                select(distinct(Product.dimensions))
                .where(Product.dimensions != "Unknown")
                .order_by(Product.dimensions)
            )
        )
    return {"brands": brands, "cities": cities, "dimensions": dimensions}


filters = load_filters()
with st.sidebar:
    st.header("Filters")
    brand = st.selectbox("Brand", ["All", *filters["brands"]])
    dimensions = st.selectbox("Dimensions", ["All", *filters["dimensions"]])
    city = st.selectbox("City", ["All", *filters["cities"]])
    model_q = st.text_input("Model contains")
    seller_q = st.text_input("Seller contains")
    availability = st.selectbox("Availability", ["All", "in_stock", "out_of_stock", "unknown"])
    currency = st.text_input("Currency (IRR/TMN/USD/EUR)", value="")
    min_price = st.number_input("Min price (minor units)", min_value=0, value=0, step=1000)
    max_price = st.number_input("Max price (minor units, 0=any)", min_value=0, value=0, step=1000)
    st.divider()
    st.write("DB:", settings.database_url)


tab_offers, tab_products, tab_sellers, tab_reports = st.tabs(
    ["Offers", "Product analytics", "Sellers", "Daily report"]
)

with tab_offers:
    with session_factory() as session:
        stmt = (
            select(PriceRecord, Product, Seller)
            .join(Product, Product.id == PriceRecord.product_id)
            .join(Seller, Seller.id == PriceRecord.seller_id)
            .order_by(desc(PriceRecord.publication_date))
            .limit(500)
        )
        if brand != "All":
            stmt = stmt.where(Product.brand == brand)
        if dimensions != "All":
            stmt = stmt.where(Product.dimensions == dimensions)
        if city != "All":
            stmt = stmt.where(Seller.location == city)
        if model_q:
            stmt = stmt.where(Product.model.ilike(f"%{model_q}%"))
        if seller_q:
            like = f"%{seller_q}%"
            stmt = stmt.where(Seller.business_name.ilike(like) | Seller.telegram_username.ilike(like))
        if availability != "All":
            stmt = stmt.where(PriceRecord.availability == availability)
        if currency.strip():
            stmt = stmt.where(PriceRecord.currency == currency.strip().upper())
        if min_price > 0:
            stmt = stmt.where(PriceRecord.amount_minor >= min_price)
        if max_price > 0:
            stmt = stmt.where(PriceRecord.amount_minor <= max_price)

        rows = []
        for record, product, seller_row in session.execute(stmt).all():
            rows.append(
                {
                    "date": record.publication_date,
                    "brand": product.brand,
                    "model": product.model,
                    "dimensions": product.dimensions,
                    "condition": product.condition,
                    "price": _money(record.amount_minor, record.currency),
                    "price_type": record.price_type,
                    "availability": record.availability,
                    "seller": seller_row.business_name,
                    "phone": seller_row.phone or "",
                    "whatsapp": seller_row.whatsapp or "",
                    "telegram": seller_row.telegram_username or "",
                    "city": seller_row.location,
                    "source": record.message_link or "",
                    "product_id": product.id,
                    "seller_id": seller_row.id,
                    "record_id": record.id,
                }
            )
    st.subheader("Latest offers")
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

with tab_products:
    st.subheader("Market comparison (identical specs + same currency)")
    pid = st.number_input("Product ID", min_value=0, value=0, step=1)
    cur = st.text_input("Currency for comparison", value="TMN")
    if pid > 0 and cur.strip():
        with session_factory() as session:
            product = session.get(Product, int(pid))
            if not product:
                st.error("Product not found")
            else:
                st.write(_serialize := {
                    "brand": product.brand,
                    "model": product.model,
                    "dimensions": product.dimensions,
                    "condition": product.condition,
                    "type": product.tire_type,
                    "country": product.country,
                })
                summary = market_summary(session, int(pid), cur.strip().upper())
                c1, c2, c3, c4 = st.columns(4)
                c1.metric("Latest", _money(summary.latest.amount_minor, cur) if summary.latest else "Unknown")
                c2.metric("Cheapest", _money(summary.cheapest.amount_minor, cur) if summary.cheapest else "Unknown")
                c3.metric("Average", _money(summary.average_minor, cur) if summary.average_minor else "Unknown")
                c4.metric("Samples", summary.sample_size)

                st.markdown("**Seller comparison**")
                st.dataframe(pd.DataFrame(compare_sellers(session, int(pid), cur.strip().upper())), use_container_width=True)
                st.markdown("**Price history**")
                hist = [
                    {
                        "date": p.publication_date,
                        "seller": p.seller_name,
                        "price": _money(p.amount_minor, p.currency),
                        "price_type": p.price_type,
                        "availability": p.availability,
                        "source": p.message_link,
                    }
                    for p in price_history(session, int(pid), currency=cur.strip().upper())
                ]
                st.dataframe(pd.DataFrame(hist), use_container_width=True)
                st.markdown("**Anomalies**")
                st.dataframe(pd.DataFrame(detect_anomalies(session, int(pid), cur.strip().upper())), use_container_width=True)
    else:
        st.info("Pick a Product ID from the Offers table to see history/comparison.")

with tab_sellers:
    with session_factory() as session:
        sellers = list(session.scalars(select(Seller).order_by(desc(Seller.updated_at)).limit(500)))
        rows = [
            {
                "id": s.id,
                "business_name": s.business_name,
                "telegram_username": s.telegram_username,
                "phone": s.phone,
                "whatsapp": s.whatsapp,
                "location": s.location,
                "source_channel": s.source_channel,
            }
            for s in sellers
        ]
    st.subheader("Seller profiles")
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

with tab_reports:
    st.subheader("Daily report preview")
    report_date = st.text_input("Report date (YYYY-MM-DD, empty=today UTC)", value="")
    with session_factory() as session:
        report = build_daily_report(session, report_date=report_date or None)
    st.json(
        {
            "report_date": report.report_date,
            "new_products": len(report.new_products),
            "new_sellers": len(report.new_sellers),
            "updated_prices": len(report.updated_prices),
            "price_changes": len(report.price_changes),
            "no_longer_available": len(report.no_longer_available),
        }
    )
    for name, rows in [
        ("New products", report.new_products),
        ("Updated prices", report.updated_prices),
        ("Cheapest by product", report.cheapest_by_product),
        ("New sellers", report.new_sellers),
        ("Price changes", report.price_changes),
        ("No longer available", report.no_longer_available),
    ]:
        st.markdown(f"**{name}**")
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
