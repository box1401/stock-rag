# Stock Dashboard

## 最新每日雷達
```dataview
TABLE WITHOUT ID
  file.link AS "報告",
  dateformat(file.cday, "MM-dd") AS "日期"
FROM "Daily_Reports"
WHERE contains(tags, "#daily")
SORT file.cday DESC
LIMIT 21
```

## 最新週報
```dataview
TABLE WITHOUT ID
  file.link AS "報告",
  dateformat(file.cday, "MM-dd") AS "日期"
FROM "Daily_Reports"
WHERE contains(tags, "#weekly")
SORT file.cday DESC
LIMIT 21
```

## 依個股查詢
```dataview
TABLE WITHOUT ID
  file.link AS "報告",
  dateformat(file.cday, "MM-dd") AS "日期"
FROM "Daily_Reports"
WHERE contains(tags, "#s2330")
SORT file.cday DESC
LIMIT 10
```

> 將 `#s2330` 改為其他代碼即可查詢不同個股，例如 `#s2454`、`#s2317`。
