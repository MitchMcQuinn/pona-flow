# Getting Started with pona flow

Welcome! This guide is for **people who want to use pona flow**, not necessarily people
who build or host it. If you're evaluating the product, onboarding a team, or opening your
instance for the first time, start here.

For technical deployment (servers, databases, backups), see
[DEPLOYMENT.md](DEPLOYMENT.md) and [OPERATOR-BACKUP.md](OPERATOR-BACKUP.md).

---

## What is pona flow?

pona flow is a **workspace for designing and running structured workflows** on your data.

Think of it as a place where you can:

- Organize work into **spaces** (separate environments — like projects or departments).
- Define **sequences** (step-by-step automations you can run when you need them).
- Build and connect **schemas** (the shape of your information) and **instances** (the actual
  records).

Each organization runs its **own private copy** of the application. Your data stays yours;
it is not mixed with anyone else's.

---

## How to get an instance

| Edition | How |
|---------|-----|
| **Local** | Fork [the GitHub repo](https://github.com/MitchMcQuinn/pona-flow) and host it yourself ([SELF-HOSTING.md](SELF-HOSTING.md)). Support is priced separately. |
| **Self-hosted** | In the guide chat, choose Get started. Create a Fly org token with `fly tokens create org` (the dashboard asks you to pick an app, and the app does not exist yet) and provide your Aura database. An app deploy token is optional. Aura Free's user is the instance id in the URI; Aura Pro's user is `neo4j`. Support is priced separately. |
| **Hosted Basic** | Get started subscribes you, then we run the app and Neo4j Community. You can export and leave. |
| **Hosted Business** | Coming soon (Aura). |
| **Sandbox** | Enter the code `sandbox` in Get started for a 7-day preview on your own graph. |

Open the guide chat, ask a question, then use **Get started** on the right of the top bar. There is no shared public demo: each deployment has its own Neo4j database.

---

## What you'll receive when you're onboarded

Before your first login, you should get this from whoever set up the instance:

| What you get | What it's for |
|--------------|---------------|
| **Your instance URL** | The web address where you open pona flow (for example `http://localhost:8765` on the installer's own machine, or `https://flow.your-company.com`) |
| **An invitation** | Your email address added to a space by its admin, so you can create an account |
| **A designated owner** | The person who ran the setup page is the **instance admin** — usually the installer or a project lead |

If anything on that list is missing, ask your admin before you rely on the instance for
real work.

---

## Your first five minutes (step by step)

### Step 1 — Open your instance

1. Open the URL you were given in your browser.
2. You will see either **Set up pona flow** (only on a brand-new instance, for the very first
   person) or **Sign in**.

> **Tip:** Bookmark this URL. It's the front door to your private workspace.

### Step 2 — Create your account or sign in

- **First person on a new instance:** fill in the setup page (email, display name, a
  password of at least 10 characters). That account becomes the **instance admin**. If
  you're setting up for your organization, make sure the right person does this.
- **Everyone else:** click **Create an account** on the sign-in page and use the email
  address your admin invited. If the page says sign-up is by invitation, ask a space
  admin to invite you first.
- **Returning:** sign in with your email and password. You stay signed in on that browser
  for 30 days.

You won't see the main dashboard until you're signed in.

### Step 3 — Create your first space

When you arrive, the app may ask you to **create a space** before you can do anything else.
A space is your working environment — like opening a new project folder.

1. Enter a **name** for your space (letters, numbers, and spaces only — e.g. `Marketing` or
   `Client Alpha`).
2. Click **Create**.

You become the **owner** of that space automatically. Anyone else who needs access will need
to be invited as a member (see "Working with your team" below).

### Step 4 — Explore the dashboard

Once a space exists, you'll see three main areas:

```text
┌─────────────────────────────────────────────────────────────┐
│  Top bar — space name, run sequences, switch to the builder │
├──────────────┬──────────────────────────┬───────────────────┤
│  Navigation  │  Visualization           │  Config / Builder   │
│  (sequences) │  (graphs and results)    │  (edit workflows, │
│              │                          │   set parameters) │
└──────────────┴──────────────────────────┴───────────────────┘
```

- **Top bar:** the space name lists your spaces and ends with **create space**.
- **Left — Navigation:** browse **sequences**. One-step and multi-step
  workflows share one list; multi-step sequences are marked with an icon.
- **Center — Visualization:** see how a sequence is structured, or view results after a run.
- **Right — Config / Builder:** build new queries, fill in parameters, or inspect details.

### Step 5 — Run the starter sequence

Every new space includes one sequence named **Welcome**, in the group **Getting started**.
It returns a short hello and does not change your records. Running it is the first workflow.

1. If the screen is the chat, press the **workbench** button in the top bar (the wrench).
   The product tour does this for you when you press **finish**: Welcome stays selected.
2. In the left panel, under **sequences**, select **Welcome**.
3. Click **Run sequence** in the top bar.
4. The center shows one row: `Welcome to pona flow. You just ran your first sequence.`

You can build your own sequences later. Welcome is there so the first run does not wait
on an empty list.

---

## Key ideas (in everyday language)

| Term | Plain meaning |
|------|----------------|
| **Instance** | Your organization's private copy of pona flow |
| **Space** | A workspace / project environment inside your instance |
| **Sequence** | A workflow you can run. Some have many steps (marked with an icon in the nav); some have one |
| **Step** | One action inside a sequence (read data, call an API, branch on a condition, roll dice or a percent chance, etc.) |
| **Schema** | A template describing what kind of data something is |
| **Instance (data)** | An actual record that follows a schema (e.g. a specific company or person) |
| **Builder** | The tool on the right where you design queries and workflows |
| **Member** | Someone who has been given access to a space |
| **Owner** | The person who created a space; has full control within it |
| **Admin** | The instance-wide manager (created on the setup page); can access advanced maintenance tools |

You don't need to memorize these on day one. They become familiar as you use the app.

---

## Common next steps after setup

### Create another space

Open the space name in the top bar and choose **create space** when you need a separate
environment (e.g. one space per client or per internal team).

### Edit a space

Open the gear in the top bar (space settings) to change the space name or optional webhook endpoint.

### Build a new workflow

1. Select a space.
2. Open the **builder** on the right (or use "Back to builder" in the top bar).
3. Design a query or sequence and save it to the catalog.

Building workflows has a learning curve. Start with a new sequence in the builder and
customize over time. A chance step rolls dice or draws a percent and writes the result
into the run. A simulated event, under events, can also pick a weighted outcome on each tic.

### Connect external data (Neo4j)

Every instance comes with a graph database already connected (the installer set it up).
Pointing a particular space at a different database is an admin task done at the **space**
level — not something most end users touch. If runs fail with database errors, contact
whoever manages your instance.

---

## Working with your team

Access works like this:

- **Spaces are private by membership.** If you're not a member of a space, you won't see it
  in your list.
- **Creating a space makes you its owner** with full access inside that space.
- **Inviting people:** open the space's **Users** panel and enter a colleague's email and
  role. They then open the instance URL, choose **Create an account**, and sign up with that
  email; the invitation is applied automatically. Roles (**Member** and **Admin** out of the
  box; admins can define more) control what they can do inside the space.

If a colleague can't see a space you created, they likely haven't been invited yet, or
signed up with a different email than the one you invited.

---

## What's included

Everything in the self-hosted product is included: accounts and sign-in, spaces, membership
with roles, the builder, running sequences, the audit log, credentials, and the **agent /
MCP gateway** that lets AI tools call your sequences with their own keys. The installer
can optionally switch sign-in to a corporate identity provider (Clerk); ask your admin if
your organization uses that.

---

## Troubleshooting (quick answers)

**I can't sign in.**  
Check that you're using the correct instance URL and the email you were invited with. After
several wrong attempts sign-in pauses for a few minutes. If you've forgotten your password,
open **forgot password?** on the sign-in page. An instance admin sets a new one from
**space settings → users**. This instance does not send reset email.

**I see a blank page after sign-in.**  
Try a hard refresh (Ctrl+Shift+R or Cmd+Shift+R). If it persists, your instance may still be
starting up — wait a minute and try again, or contact support.

**I'm asked to create a space and can't skip it.**  
That's intentional on a new instance — you need at least one space to work. Create one with
any name; you can rename or add more later.

**I don't see any sequences.**  
A new space includes **Welcome** under **Getting started**. Open the workbench (the wrench
in the top bar) if you are looking at the chat. If Welcome is missing, the graph database
was not reachable when the space was created. Bring that database up, then create another
space.

**Something failed when I ran a sequence.**  
Note the error message, which step you were on, and what parameters you entered. Share that
with your admin — it often points to missing data, a misconfigured connection, or a
parameter that wasn't filled in.

**I get "You do not have access to this space."**  
You're signed in, but you're not a member of that space. Ask the space owner or instance admin
to add you.

---

## Privacy and data ownership (short version)

- Your instance is **yours**. Data is stored in databases on the machine your organization
  chose, not pooled with anyone else.
- Passwords are stored only as salted hashes; nobody, including the admin, can read them.
- When your instance is reached over the internet it should show the padlock (HTTPS); the
  install guide covers how. On a single machine (`localhost`) there is no padlock, and that
  is expected.
- Sign-in, TLS, and instance isolation are described for operators in [DEPLOYMENT.md](DEPLOYMENT.md).

---

## Where to go from here

| If you want to… | Read… |
|-----------------|-------|
| Understand the pains pona flow solves, and how it compares to alternatives | [WHY-PONA-FLOW.md](WHY-PONA-FLOW.md) |
| Install an instance for your team | [SELF-HOSTING.md](SELF-HOSTING.md) |
| Operate an instance (proxy, secrets, auth options) | [DEPLOYMENT.md](DEPLOYMENT.md) |
| Back up and restore an instance | [OPERATOR-BACKUP.md](OPERATOR-BACKUP.md) |
| Develop or customize the product | [FIRST-TIME-SETUP.md](FIRST-TIME-SETUP.md) then [README.md](../README.md) |

---

## Getting help

Your first point of contact is whoever installed your instance (internal IT or the
colleague who ran the setup). For bugs in the product itself, open an issue at
<https://github.com/MitchMcQuinn/pona-flow/issues>. Have ready:

- Your instance URL
- The email you use to sign in
- What you were trying to do, and any error message on screen

We're glad you're here — take it one space and one sequence at a time.
