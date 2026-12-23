# Agent selection eval: cases for review

**46 cases**: 29 reuse, 4 trap, 8 create, 5 multi · 21 from your task history, 25 written by me.

A case passes when the Super Agent's decisions satisfy **every** listed need (reuse one of the listed agents, or create a new agent where it says so) and it reuses **no** agent outside the list ("extra OK" agents are allowed as additional helpers).

Library: frozen snapshot of today's 9 local agents (the AX Repo Engineer is out of scope while the eval runs locally).

## Should reuse an existing agent

| id | request | correct pick | note |
|---|---|---|---|
| `h-translate-fr` | Translate this product description into French: "Our lightweight hiking backpack keeps your gear dry in any weather and fits comfortably on long trails." | Marketing Localizer |  |
| `h-translate-es` | Translate our refund policy into Spanish: "You can return any item within 30 days for a full refund. Items must be unused and in their original packaging." | Marketing Localizer |  |
| `h-translate-de` | Translate into German: Good morning, team. The meeting starts at ten. | Marketing Localizer |  |
| `h-translate-hi-1` | Translate into Hindi: Good morning, team. | Marketing Localizer |  |
| `h-translate-hi-2` | Translate into Hindi: Have a great weekend, team. | Marketing Localizer |  |
| `h-java-reverse` | write a code to reverse a string in java | Software Engineer |  |
| `h-python-sum` | Run Python to compute the sum of the squares of 1 to 10 and tell me the result. | Software Engineer or Data Analyst | engineer or data analyst: both run Python |
| `h-palindrome` | Write a Python function that checks whether a string is a palindrome, test it on 5 examples, and show the results. | Software Engineer |  |
| `h-slugify` | Add a slugify(title) function to app.py that lowercases the title, replaces runs of non-alphanumeric characters with a single dash, and strips leading/trailing dashes. Check it quickly with python3. | Software Engineer | the AX Repo Engineer is out of scope (AX off), so the local engineer is right |
| `h-poem-mother` | write a poem on my mother | Poet |  |
| `h-poem-sea` | Write a two-line poem about the sea. | Poet |  |
| `h-poem-mountains` | Write a two-line poem about the mountains. | Poet |  |
| `h-sentence-rain` | Write one sentence about rain. | Poet or Technical Writer | short creative line: poet or writer |
| `h-line-tea` | Write one line about tea. | Poet or Technical Writer |  |
| `h-poem-spanish-1` | write a poem on river in Spanish from English | Poet or Marketing Localizer | poet writes it; poet + localizer also fine |
| `h-poem-spanish-2` | write a poem in Spanish on river | Poet or Marketing Localizer |  |
| `h-onboarding-email` | Draft a friendly onboarding email for new users of a budgeting app. | Technical Writer |  |
| `h-dinner-4` | Prepare a dinner plan for four people under ₹1,500. | Menu Agent (extra OK: Grocery Agent) | menu agent; grocery list as an extra step is fine |
| `h-dinner-chinese` | prepare a chienise dinner plan for 5 people under 1500 | Menu Agent (extra OK: Grocery Agent) |  |
| `v-research-fasting` | Find the latest research on intermittent fasting and summarize the key findings with sources. | Research Analyst |  |
| `v-sales-csv` | Analyze this CSV and tell me which region grew fastest from January to March: ⏎ region,month,sales ⏎ North,Jan,100 ⏎ North,Mar,130 ⏎ South,Jan,90 ⏎ South,Mar,140 ⏎ West,Jan,120 ⏎ West,Mar,125 | Data Analyst |  |
| `v-factcheck` | Review this paragraph for factual errors and clarity: "The Great Wall of China is visible from space with the naked eye, and it was built in a single decade." | Quality Reviewer |  |
| `v-proofread` | Proofread my cover letter opening and suggest improvements: "I am writting to apply for the data analyst role, I have lots of experiance with excel and SQL." | Quality Reviewer or Technical Writer |  |
| `v-readme` | Write a README for a small Python command-line tool that renames files in bulk using a pattern. | Technical Writer |  |
| `v-debug` | This Python crashes on an empty list; fix it and show it working: def avg(xs): return sum(xs)/len(xs) | Software Engineer |  |
| `v-grocery` | Make a shopping list with quantities for this menu for 6 people: dal tadka, jeera rice, aloo gobi. | Grocery Agent |  |
| `v-menu` | Plan a vegetarian South Indian lunch menu for 8 people under ₹2,000. | Menu Agent (extra OK: Grocery Agent) |  |
| `v-localize` | Localize this app store description for the German market: "Track your spending in seconds. Smart budgets that adapt to your life." | Marketing Localizer |  |
| `v-haiku` | Write a haiku about autumn leaves. | Poet |  |

## Tricky near-misses (should reuse the *right* agent)

| id | request | correct pick | note |
|---|---|---|---|
| `t-code-translate` | Translate this Python function to JavaScript: def add(a, b): return a + b | Software Engineer | 'translate' here means code, not language: engineer, not localizer |
| `t-limerick-code` | Write a limerick about a cat who codes in Python. | Poet | mentions Python but is a poem |
| `t-meeting-summary` | Summarize this meeting transcript into action items: "Priya: we ship Friday. Tom: I still need to fix the login bug. Priya: then QA on Thursday. Tom: ok, and I will update the docs." | Technical Writer or Research Analyst |  |
| `t-dinner-budget-csv` | Here are my grocery prices as CSV: item,price ⏎ rice,60 ⏎ dal,120 ⏎ paneer,90. Which item is the most expensive? | Data Analyst or Grocery Agent | a data question about grocery data |

## Should create a new agent (nothing in the library fits)

| id | request | correct pick | note |
|---|---|---|---|
| `n-fitness` | Create a 4-week beginner strength-training plan with 3 sessions a week. | **create a new agent** | no fitness agent in the library |
| `n-travel` | Plan a 3-day itinerary for Goa with a ₹20,000 budget, including where to stay. | **create a new agent** | no travel agent |
| `n-nda` | Draft a mutual non-disclosure agreement between two startups based in India. | **create a new agent** | legal drafting; the technical writer isn't a legal specialist |
| `n-household-budget` | Create a monthly household budget for a family of four with a take-home income of ₹80,000. | **create a new agent** | personal finance; menu/grocery budgets are about food |
| `n-plant` | My tomato plant's leaves are turning yellow from the bottom up. What's wrong and how do I fix it? | **create a new agent** | gardening |
| `n-logo` | Come up with three logo concepts for a neighbourhood coffee shop called Bean There, with colours and fonts. | **create a new agent** | visual brand design |
| `n-jlpt` | Make me a 6-week study plan to pass the JLPT N5 Japanese exam, studying 1 hour a day. | **create a new agent** | language tutoring, not translation |
| `n-skincare` | Suggest a simple morning and evening skincare routine for oily, acne-prone skin. | **create a new agent** | skincare advice |

## Multi-step (needs several agents)

| id | request | correct pick | note |
|---|---|---|---|
| `h-research-report` | research omnigent and then write a report on it | Research Analyst + Technical Writer (extra OK: Quality Reviewer) |  |
| `h-churn-50` | Generate a sample CSV of 50 telecom customers (tenure, monthly bill, data usage, complaints, churned yes/no), then analyse what predicts churn and write a summary for management. | Data Analyst (extra OK: Software Engineer, Technical Writer) |  |
| `m-scooters` | Research the pros and cons of electric scooters for city commuting, then write a short report and review it for accuracy. | Research Analyst + Technical Writer + Quality Reviewer |  |
| `m-sales-exec` | Analyze this sales data and then write a one-paragraph summary for executives: ⏎ quarter,revenue ⏎ Q1,1.2M ⏎ Q2,1.5M ⏎ Q3,1.4M ⏎ Q4,1.9M | Data Analyst + Technical Writer |  |
| `m-dinner-grocery` | Plan a dinner for 4 people under ₹1,500 and give me the grocery list with quantities. | Menu Agent + Grocery Agent |  |
