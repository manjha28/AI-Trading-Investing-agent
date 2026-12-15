"""TEST FIXTURES: raw answers captured from BSE's public IPO pages on 2026-12-15 (see app.research.ipo.sources.BseSource and CHANGELOG.md), saved under
/opt/nexus/ipo_history/raw/bse/ on the server. Nothing here is read by the app; used only to check the BSE parsers and source against real shapes."""

# GET https://api.bseindia.com/BseIndiaAPI/api/GetPublicIssue_par_updated/w?flag=1&scrip_Name=&ir_flag=&status=&exchange=SME
# Three fresh-issue rows (two IPOs, one FPO) on the SME platform and several unrelated BuyBack rows BSE's own "SME" filter still includes (no platform
# named at all): exercises bse_issue_fields raising FormatUnrecognised for both "not a fresh issue" and "names no exchange platform".
ISSUE_LIST_SME = {
    "Table": [
        {"Scrip_cd": 4981, "Scrip_Name": "GOVINDAH NUTRITION LIMITED", "short_name": None, "Start_Dt": "2026-12-11T00:00:00", "End_Dt": "2026-12-15T00:00:00",
         "Price_Band": "169.00 - 178.00", "Face_Val": 10.0, "IR_flag": "IPO", "IR_FLAG_FULL": "IPO", "Status": "L", "eXCHANGE_PLATFORM": "SME",
         "FloorPrice": None, "IssueSize": 4049600, "FLAG": 1, "IPO_NO": 8137, "Is_retailertype": 1,
         "navigate_url": "https://www.bseindia.com/markets/publicIssues/DisplayIPO?id=4981&type=IPO&idtype=1&status=L&IPONo=8137&startdt=11/12/2026",
         "URL": None, "Cum_Shares_BuyBack": None, "RN": 1, "LONG_NAME": None, "series": ""},
        {"Scrip_cd": 533169, "Scrip_Name": "MANINFRA", "short_name": "MAN INFRA", "Start_Dt": "2026-09-09T00:00:00", "End_Dt": "2026-12-16T00:00:00",
         "Price_Band": "171.00", "Face_Val": 2.0, "IR_flag": "BuyBack", "IR_FLAG_FULL": "BuyBack", "Status": "L", "eXCHANGE_PLATFORM": None,
         "FloorPrice": "", "IssueSize": 0, "FLAG": 13, "IPO_NO": 1, "Is_retailertype": 0,
         "navigate_url": "https://www.bseindia.com/markets/publicIssues/DisplayIPO?id=533169&type=BuyBack&idtype=1&status=L&IPONo=1&startdt=09/09/2026",
         "URL": "https://www.bseindia.com/stock-share-price/man-infraconstruction-ltd/maninfra/533169/", "Cum_Shares_BuyBack": None, "RN": 1,
         "LONG_NAME": "Man Infraconstruction Ltd", "series": ""},
        {"Scrip_cd": 4987, "Scrip_Name": "Paptech Corp Limited", "short_name": None, "Start_Dt": "2026-12-15T00:00:00", "End_Dt": "2026-12-17T00:00:00",
         "Price_Band": "95.00 - 100.00", "Face_Val": 10.0, "IR_flag": "IPO", "IR_FLAG_FULL": "IPO", "Status": "L", "eXCHANGE_PLATFORM": "SME",
         "FloorPrice": None, "IssueSize": 3996000, "FLAG": 1, "IPO_NO": 8143, "Is_retailertype": 1,
         "navigate_url": "https://www.bseindia.com/markets/publicIssues/DisplayIPO?id=4987&type=IPO&idtype=1&status=L&IPONo=8143&startdt=15/12/2026",
         "URL": None, "Cum_Shares_BuyBack": None, "RN": 1, "LONG_NAME": None, "series": ""},
        {"Scrip_cd": 4989, "Scrip_Name": "META TECH VENTURES LIMITED", "short_name": None, "Start_Dt": "2026-12-15T00:00:00", "End_Dt": "2026-12-17T00:00:00",
         "Price_Band": "77.00", "Face_Val": 10.0, "IR_flag": "FPO", "IR_FLAG_FULL": "FPO", "Status": "L", "eXCHANGE_PLATFORM": "SME",
         "FloorPrice": None, "IssueSize": 2100800, "FLAG": 2, "IPO_NO": 8144, "Is_retailertype": 1,
         "navigate_url": "https://www.bseindia.com/markets/publicIssues/DisplayIPO?id=4989&type=FPO&idtype=1&status=L&IPONo=8144&startdt=15/12/2026",
         "URL": None, "Cum_Shares_BuyBack": None, "RN": 1, "LONG_NAME": None, "series": ""},
        {"Scrip_cd": 500027, "Scrip_Name": "ATUL", "short_name": "ATUL LTD.", "Start_Dt": "2026-11-02T00:00:00", "End_Dt": "2027-02-08T00:00:00",
         "Price_Band": "7500.00", "Face_Val": 10.0, "IR_flag": "BuyBack", "IR_FLAG_FULL": "BuyBack", "Status": "L", "eXCHANGE_PLATFORM": None,
         "FloorPrice": "", "IssueSize": 0, "FLAG": 13, "IPO_NO": 1, "Is_retailertype": 0,
         "navigate_url": "https://www.bseindia.com/markets/publicIssues/DisplayIPO?id=500027&type=BuyBack&idtype=1&status=L&IPONo=1&startdt=02/11/2026",
         "URL": "https://www.bseindia.com/stock-share-price/atul-ltd/atul/500027/", "Cum_Shares_BuyBack": None, "RN": 1, "LONG_NAME": "Atul Ltd", "series": ""},
    ],
}

# The same answer, unfiltered (exchange= blank): mixes MainBoard and SME rows in one Table, confirming one page load is enough to see both.
ISSUE_LIST_ALL_EXTRA_ROW = {
    "Scrip_cd": 4982, "Scrip_Name": "Atomberg Technologies Limited", "short_name": None, "Start_Dt": "2026-12-11T00:00:00", "End_Dt": "2026-12-15T00:00:00",
    "Price_Band": "120.00 - 127.00", "Face_Val": 10.0, "IR_flag": "IPO", "IR_FLAG_FULL": "IPO", "Status": "L", "eXCHANGE_PLATFORM": "MainBoard",
    "FloorPrice": None, "IssueSize": 57736392, "FLAG": 1, "IPO_NO": 8138, "Is_retailertype": 1,
    "navigate_url": "https://www.bseindia.com/markets/publicIssues/DisplayIPO?id=4982&type=IPO&idtype=1&status=L&IPONo=8138&startdt=11/12/2026",
    "URL": None, "Cum_Shares_BuyBack": None, "RN": 1, "LONG_NAME": None, "series": "",
}

# GET https://api.bseindia.com/BseIndiaAPI/api/ipo_details_ng/w?stripono=8137 (trimmed to the rows bse_detail_fields reads)
IPO_DETAILS_SME = {
    "TableRows": [
        {"Label": "ScripName", "Value": "GOVINDAH NUTRITION LIMITED", "LinkText": None, "LinkUrl": None, "IsBold": True, "IsMultiLine": False, "MultilineValues": []},
        {"Label": "Market Lot", "Value": "800", "LinkText": None, "LinkUrl": None, "IsBold": True, "IsMultiLine": False, "MultilineValues": []},
        {"Label": "Minimum Bid Quantity", "Value": "1,600", "LinkText": None, "LinkUrl": None, "IsBold": True, "IsMultiLine": False, "MultilineValues": []},
        {"Label": "Prospectus & GID", "Value": "https://www.bseindia.com/downloads/ipo/RHP&GID_101220262131.zip", "LinkText": None, "LinkUrl": None,
         "IsBold": True, "IsMultiLine": False, "MultilineValues": []},
    ],
}

# GET https://api.bseindia.com/BseIndiaAPI/api/GetMkt_ISSUE_BBS_IPO/w?IPO_NO=8137 (trimmed: IPONO_0 is the same label/value metadata as ipo_details_ng;
# IPONO_2/IPONO_3 are the price-wise cumulative demand curve, BSE's only public bid data -- never a category-wise QIB/NII/retail split).
IPO_BBS_SME = {
    "IPONO_0": [{"ScripName": "GOVINDAH NUTRITION LIMITED", "IPO_NO": "8137", "Market_Lot": "800", "Prospectus_GID": "https://www.bseindia.com/downloads/ipo/RHP&GID_101220262131.zip"}],
    "IPONO_1": [{"NEW_ID": "8550a89d-2a06-4f4b-9d8e-640d612f982e", "IPO_NO": "8137", "DYN_COLNAME": "", "DYN_COLValue": "", "INSERT_DTTM": "15-12-2026 09:51:41", "DYN_ORDER": "1"}],
    "IPONO_2": [
        {"Price": "169.00", "Quantity": "4942400", "Price1": "169", "process_dttm": "15-12-2026 10:58:38"},
        {"Price": "170.00", "Quantity": "3827200", "Price1": "170", "process_dttm": "15-12-2026 10:58:38"},
        {"Price": "178.00", "Quantity": "3842400", "Price1": "178", "process_dttm": "15-12-2026 10:58:38"},
    ],
    "IPONO_3": [
        {"Price": "169.00", "Quantity": "4942400", "Price1": "169", "process_dttm": "15-12-2026 11:00:00"},
        {"Price": "170.00", "Quantity": "3827200", "Price1": "170", "process_dttm": "15-12-2026 11:00:00"},
    ],
    "IPONO_4": [],
    "status": "success",
}
