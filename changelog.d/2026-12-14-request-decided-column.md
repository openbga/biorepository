---
date: 2026-12-14
type: changed
impact: low
title: See when each request was decided and enter filter dates as YYYY-MM-DD
area: Requests
link: distribution:request-list
pr: 145
---
The Requests register has a Decided column, sortable and in the CSV export, with the latest decision's date and time; when you filter by decision date it shows the latest decision in that range, so you can see why a request matched. The decision and dispatch date filters on Requests and Shipments now accept only dates written as YYYY-MM-DD, as the date picker and shared links write them, and show an error for any other form instead of guessing the day and month.
