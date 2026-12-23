# Output-quality eval: inputs (20 cases from real task history)

Source: every distinct request in `data/agent_factory.db` tasks, near-duplicates merged. Each is run end to end (split → pick agents → agents work → Super Agent combines) on each model; the judge compares each model's final answer with Opus's frozen answer.

**Left out:** the blocked abusive-language request (blocked by the guard, so there is no answer to judge); the slugify `app.py` change (needs AX and the git repo; graded by tests, not a judge); duplicates: 2 more Hindi greetings, the short French backpack version, "write a poem on mother", the second Spanish river poem, the ₹-less dinner plan, the 500-customer churn variant.

| id | category | agents | status in history |
|---|---|---|---|
| tr-fr-backpack | translate | single-agent | completed |
| tr-es-refund | translate | single-agent | completed |
| tr-de-meeting | translate | single-agent | completed |
| tr-hi-morning | translate | single-agent | completed |
| tr-hi-weekend | translate | single-agent | completed |
| code-java-reverse | code | single-agent | completed |
| code-sum-squares | code | single-agent | completed |
| code-palindrome | code | single-agent | completed |
| short-rain | short-writing | single-agent | completed |
| short-monsoon | short-writing | single-agent | failed |
| short-tea | short-writing | single-agent | failed |
| poem-sea | poem | single-agent | completed |
| poem-mountains | poem | single-agent | completed |
| poem-mother | poem | single-agent | failed,completed |
| poem-river-es | poem | single-agent | completed |
| research-omnigent | research | multi-agent | completed |
| email-onboarding | writing | single-agent | completed |
| plan-dinner-4 | planning | single-agent | completed,cancelled |
| plan-dinner-chinese | planning | single-agent | completed |
| data-churn-50 | data | multi-agent | completed |

## tr-fr-backpack

````text
Translate this product description into French: "Our lightweight hiking backpack keeps your gear dry in any weather and fits comfortably on long trails."
````

## tr-es-refund

````text
Translate our refund policy into Spanish: "You can return any item within 30 days for a full refund. Items must be unused and in their original packaging."
````

## tr-de-meeting

````text
Translate into German: Good morning, team. The meeting starts at ten.
````

## tr-hi-morning

````text
Translate into Hindi: Good morning, team.
````

## tr-hi-weekend

````text
Translate into Hindi: Have a great weekend, team.
````

## code-java-reverse

````text
write a code to reverse a string in java
````

## code-sum-squares

````text
Run Python to compute the sum of the squares of 1 to 10 and tell me the result.
````

## code-palindrome

````text
Write a Python function that checks whether a string is a palindrome, test it on 5 examples, and show the results.
````

## short-rain

````text
Write one sentence about rain.
````

## short-monsoon

````text
Write one short sentence about monsoon rain in Mumbai.
````

## short-tea

````text
Write one line about tea.
````

## poem-sea

````text
Write a two-line poem about the sea.
````

## poem-mountains

````text
Write a two-line poem about the mountains.
````

## poem-mother

````text
write a poem on my mother
````

## poem-river-es

````text
write a poem in Spanish on river
````

## research-omnigent

````text
research omnigent and then write a report on it
````

## email-onboarding

````text
Draft a friendly onboarding email for new users of a budgeting app.
````

## plan-dinner-4

````text
Prepare a dinner plan for four people under ₹1,500.
````

## plan-dinner-chinese

````text
prepare a chienise dinner plan for 5 people under 1500
````

## data-churn-50

````text
Generate a sample CSV of 50 telecom customers (tenure, monthly bill, data usage, complaints, churned yes/no), then analyse what predicts churn and write a summary for management.
````
