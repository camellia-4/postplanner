# PostPlanner: project specification (final version)

**One sentence:** PostPlanner writes a 7-day Instagram plan for a small local food business. It bases the plan on the real weather forecast and public holidays for the business's city, and saves the posts the owner chooses.

**Live:** https://postplanner.onrender.com

## Audience
Owners of small food businesses (cafés, bakeries, dessert shops) who run their own Instagram page with no marketing staff.

## Problem
These owners need fresh post ideas every week but have no time to plan them. Generic AI prompts ignore what's actually happening that week: rain, heat or a public holiday.

## Core features
1. **Business profile:** city, country, menu, offers, tone and caption language, with input validation.
2. **Weekly plan:** the app fetches the weather (Open-Meteo, with MET Norway as backup) and the holidays (Nager.Date), then Gemini writes 7 posts in one call. If the AI fails, built-in rules write the plan from the same data, and the plan is labelled as such. Every step is shown with its result and timing.
3. **Save and track:** save single posts ("✓ Saved"), edit or copy captions, and tick posts Posted. The dashboard shows the full plan history; Saved plans shows only the saved posts, grouped by week.

**Plus:**
- Login with a 6-digit code sent by email (Brevo).
- Per-account privacy.
- A permanent Postgres database (Neon).
- An account page with data export and account deletion.

## Demo flow
Log in → open the business → Generate → open "How this plan was made" → save 2 posts → Saved plans → tick Posted.

**Failure case:** an unknown city or country code (and/or the AI being down) → each step is labelled "failed" with its reason, the plan is still produced by the built-in planner, and no weather is invented.

## Architecture
Browser → Flask app on Render (free) → Neon Postgres. The app calls Open-Meteo / MET Norway, Nager.Date, Gemini and Brevo over HTTPS, with all keys stored in environment variables.

**Key decision:** version 1 was an agent (Gemini calling the two tools itself) and timed out on the free server. Version 2 fetches the data first and makes one AI call, with a rule-based fallback.

## Acceptance criteria
- [x] Invalid input is rejected with clear messages.
- [x] A plan has 7 posts and shows the weather, holiday and AI steps.
- [x] Data persists across restarts (Postgres).
- [x] Saving, unsaving and Posted work without a page reload; Saved plans shows only saved posts.
- [x] Failures in the AI, weather, holidays or email give a readable message or a labelled fallback.
- [x] Users can't see each other's data.
- [x] Online on a free host.

## Known limitations
- The AI step takes about a minute and sometimes fails (the fallback covers it).
- Login emails may land in spam, because they're sent from a Gmail address.
- The free server sleeps, so the first visit is slow.
- Fallback captions are English only.
