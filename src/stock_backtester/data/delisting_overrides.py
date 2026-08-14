"""Audited terminal-event facts that cannot be inferred from a delisting list."""

from __future__ import annotations

from typing import Final

FORCED_DELISTING_TRANSFER_SOURCES: Final[dict[str, str]] = {
    "SSE": (
        "SSE forced-delisting transfer rule: exchange-delisted shares enter the NEEQ "
        "delisting board; active cash-option and merger cases in the 2016-2026 sample "
        "are separately overridden: https://www.sse.com.cn/lawandrules/"
        "sselawsrules2025/stocks/mainipo/c/c_20250516_10779154.shtml"
    ),
    "SZSE": (
        "SZSE/NEEQ forced-delisting transfer rule: exchange-delisted shares enter the "
        "NEEQ delisting board; active cash-option and merger cases in the 2016-2026 "
        "sample are separately overridden: https://www.szse.cn/disclosure/notice/"
        "t20220429_592690.html"
    ),
}

DELISTING_SETTLEMENT_OVERRIDES: Final[dict[str, dict[str, object]]] = {
    # These active delistings offered an all-share cash option to ordinary
    # unrestricted shareholders.  The engine models the research account as
    # exercising that option, instead of silently carrying the shares into the
    # delisted-share board or writing them to zero.
    "000627": {
        "settlement_type": "cash_acquisition",
        "cash_per_share": 1.60,
        "source": (
            "CNInfo 2025 Tianmao active-delisting cash-option implementation notice; "
            "research assumption: eligible unrestricted account exercises all shares: "
            "https://static.cninfo.com.cn/finalpage/2025-09-10/1224648264.PDF"
        ),
    },
    "000666": {
        "settlement_type": "cash_acquisition",
        "cash_per_share": 9.24,
        "source": (
            "CNInfo 2023 Jingwei Textile active-delisting cash-option notice; research "
            "assumption: eligible unrestricted account exercises all shares: "
            "https://static.cninfo.com.cn/finalpage/2023-09-15/1217860311.PDF"
        ),
    },
    "600677": {
        "settlement_type": "cash_acquisition",
        "cash_per_share": 4.18,
        "source": (
            "SSE 2021 Aerospace Communications active-delisting cash option; research "
            "assumption: eligible unrestricted account exercises all shares: "
            "https://pdf.dfcfw.com/pdf/H2_AN202102191463460090_1.pdf"
        ),
    },
    "600680": {
        "settlement_type": "cash_acquisition",
        "cash_per_share": 6.74,
        "source": (
            "SSE 2019 Shanghai Potevio active-delisting cash-option disclosure; research "
            "assumption: eligible unrestricted A-share account exercises all shares: "
            "https://static.cninfo.com.cn/finalpage/2019-04-26/1206102678.PDF"
        ),
    },
    "600705": {
        "settlement_type": "cash_acquisition",
        "cash_per_share": 3.54,
        "source": (
            "SSE/CNInfo 2025 AVIC Industry-Finance active-delisting cash-option notice; "
            "research assumption: eligible unrestricted account exercises all shares: "
            "https://file.finance.sina.com.cn/211.154.219.97%3A9494/MRGG/BOND/"
            "2025/2025-4/2025-04-23/22265641.PDF"
        ),
    },
    "601028": {
        "settlement_type": "cash_acquisition",
        "cash_per_share": 13.20,
        "source": (
            "SSE 2025 Yulong cash-option implementation notice; research assumption: "
            "eligible unrestricted account exercises all shares: "
            "https://file.finance.sina.com.cn/211.154.219.97%3A9494/MRGG/"
            "CNSESH_STOCK/2025/2025-4/2025-04-17/10882661.PDF"
        ),
    },
    "600213": {
        "settlement_type": "cash_acquisition",
        "cash_per_share": 6.42,
        "source": (
            "SSE/CNInfo 2025 Yaxing cash-option implementation notice; research "
            "assumption: eligible unrestricted account exercises all shares: "
            "https://notice.10jqka.com.cn/api/pdf/768a9bff72845da7.pdf"
        ),
    },
    "603056": {
        "settlement_type": "cash_acquisition",
        "cash_per_share": 19.00,
        "source": (
            "SSE 2026 Dema cash-option implementation notice; research assumption: "
            "eligible unrestricted account exercises all shares: "
            "https://money.finance.sina.com.cn/corp/view/"
            "vCB_AllBulletinDetail.php?id=11946276&stockid=603056"
        ),
    },
    "000418": {
        "settlement_type": "share_exchange",
        "replacement_symbol": "000333",
        "replacement_ratio": 1.15144821,
        "source": (
            "SZSE 2019-06-19 delisting announcement: "
            "https://disc.static.szse.cn/download/disc/disk02/finalpage/"
            "2019-06-19/79bb96bc-a3c4-4831-aa34-636bb598f5ce.PDF"
        ),
    },
    "002013": {
        "settlement_type": "share_exchange",
        "replacement_symbol": "600372",
        "replacement_ratio": 0.6647,
        "source": (
            "SZSE/CNInfo 2023-02-01 implementation notice: "
            "https://static.cninfo.com.cn/finalpage/2023-02-01/1215733583.PDF"
        ),
    },
    "600005": {
        "settlement_type": "share_exchange",
        "replacement_symbol": "600019",
        "replacement_ratio": 0.56,
        "source": (
            "SSE Baosteel/Wuhan merger disclosure: "
            "https://www.sse.com.cn/aboutus/publication/actofcourt/law/list/c/10643465/"
            "files/c6b3fcde73f646f593fd25eba8a9f6e1.pdf"
        ),
    },
    "600068": {
        "settlement_type": "share_exchange",
        "replacement_symbol": "601868",
        "replacement_ratio": 4.4337,
        "source": (
            "SSE 2021-09-14 China Energy Engineering merger implementation report: "
            "https://www.sse.com.cn/disclosure/unlistedinfo/announcement/c/new/"
            "2021-09-14/600068_20210914_1_mcD0on1V.pdf"
        ),
    },
    "000748": {
        "settlement_type": "share_exchange",
        "replacement_symbol": "000066",
        # The notice states one new share for every 0.5424 old shares.
        "replacement_ratio": 1 / 0.5424,
        "source": (
            "CNInfo 2016-10-25 Great Wall Information implementation notice: "
            "https://static.cninfo.com.cn/finalpage/2016-10-25/1202780681.PDF"
        ),
    },
    "000780": {
        "settlement_type": "share_exchange",
        "replacement_symbol": "001289",
        "replacement_ratio": 0.3407,
        "source": (
            "SZSE 2021-06-21 Longyuan/Pingzhuang merger disclosure: "
            "https://disc.static.szse.cn/disc/disk02/finalpage/"
            "2021-06-21/4d23f95f-c882-4853-9b27-e2b5d1601320.PDF"
        ),
    },
    "000916": {
        "settlement_type": "share_exchange",
        "replacement_symbol": "001965",
        "replacement_ratio": 0.6956,
        "source": (
            "SZSE 2017-11-29 Huabei Expressway implementation notice: "
            "https://disc.static.szse.cn/download/disc/disk01/finalpage/"
            "2017-11-29/ca48f21c-5eb1-4c58-87fc-2b2a95954d9e.PDF"
        ),
    },
    "600270": {
        "settlement_type": "share_exchange",
        "replacement_symbol": "601598",
        "replacement_ratio": 3.8225,
        "source": (
            "SSE 2018-12-24 Sinotrans merger notice: "
            "https://www.sse.com.cn/disclosure/announcement/general/c/"
            "c_20181225_4698811.shtml"
        ),
    },
    "600317": {
        "settlement_type": "share_exchange",
        "replacement_symbol": "601880",
        "replacement_ratio": 1.5030,
        "source": (
            "CSRC 2020-10-23 Dalian/Yingkou Port merger review feedback: "
            "https://www.csrc.gov.cn/csrc/c100094/c1565115/content.shtml"
        ),
    },
    "600723": {
        "settlement_type": "share_exchange",
        "replacement_symbol": "600859",
        "replacement_ratio": 0.3044,
        "source": (
            "CNInfo 2021-05-08 Wangfujing/Beijing Capital Retail merger report: "
            "https://static.cninfo.com.cn/finalpage/2021-05-08/1209939476.PDF"
        ),
    },
    "600837": {
        "settlement_type": "share_exchange",
        "replacement_symbol": "601211",
        "replacement_ratio": 0.62,
        "source": (
            "SSE 2024-10-10 Guotai Junan/Haitong merger report: "
            "https://www.sse.com.cn/disclosure/listedinfo/announcement/c/new/"
            "2024-10-10/601211_20241010_LCXJ.pdf"
        ),
    },
    "601989": {
        "settlement_type": "share_exchange",
        "replacement_symbol": "600150",
        # Final ratio after both companies' 2024 distributions were implemented.
        "replacement_ratio": 0.1339,
        "source": (
            "SSE 2025-07-19 CSSC/CSIC adjusted merger ratio disclosure: "
            "https://www.sse.com.cn/disclosure/listedinfo/announcement/c/new/"
            "2025-07-19/601989_20250719_EEVQ.pdf"
        ),
    },
}
