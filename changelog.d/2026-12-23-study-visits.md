---
date: 2026-12-23
type: added
impact: high
title: Choose a planned study visit when registering specimens
area: Studies
link: distribution:study-list
---
Managers can define visits and expected specimen counts on a study. Choose the visit after selecting a collection or enter its code in the specimen CSV. Aliquots and derivatives keep their parent’s recorded visit.

## Technical notes

Apply specimens migration 0012 and distribution migration 0013. Existing visit labels remain unchanged. The specimen CSV accepts an optional visit_code column. Upgrade all workers before defining visits. Once visits are in use, keep intake, splits and corrections on workers that support them.
