"""JobPilot - Your AI Career Assistant (Streamlit edition).

Run:
    pip install -r requirements.txt
    export GEMINI_API_KEY="your-key"        # Windows: set GEMINI_API_KEY=your-key
    streamlit run app.py

The API key lives only in the server environment, never in the browser.
Data is stored locally in jobpilot.db (SQLite).
"""
import json
import os
import re
import sqlite3
from datetime import date, datetime

import google.generativeai as genai
import streamlit as st
from fpdf import FPDF

DB_PATH = "jobpilot.db"
MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
DAILY_FREE_LIMIT = int(os.getenv("JOBPILOT_FREE_LIMIT", "15"))
PREMIUM = os.getenv("JOBPILOT_PREMIUM", "0") == "1"
STATUSES = ["Interested", "Applied", "Under Review", "Interview Scheduled", "Rejected", "Offer Received"]
TONES = ["Formal", "Professional", "Friendly", "Confident"]
TEMPLATES = ["Classic (ATS)", "Modern", "Compact"]

SYSTEM = (
    "You are JobPilot, an expert career coach and professional writer. "
    "Use ONLY facts present in the candidate profile. Never invent employers, degrees, skills, "
    "dates, metrics or certifications. If information needed is missing, say so in the output "
    "instead of guessing. Write natural, specific, non-generic prose tailored to the role."
)

# ---------------------------------------------------------------- database
def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with db() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS profile(id INTEGER PRIMARY KEY CHECK(id=1), data TEXT);
            CREATE TABLE IF NOT EXISTS docs(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, title TEXT,
                content TEXT, created TEXT);
            CREATE TABLE IF NOT EXISTS apps(id INTEGER PRIMARY KEY AUTOINCREMENT, company TEXT, job_title TEXT,
                applied_on TEXT, link TEXT, cv_used TEXT, status TEXT, interview_date TEXT, notes TEXT);
            CREATE TABLE IF NOT EXISTS kits(id INTEGER PRIMARY KEY AUTOINCREMENT, company TEXT, job_title TEXT,
                data TEXT, created TEXT);
            CREATE TABLE IF NOT EXISTS usage(day TEXT PRIMARY KEY, n INTEGER);
            """
        )


PROFILE_FIELDS = [
    "full_name", "email", "phone", "location", "education", "university", "graduation_year",
    "technical_skills", "soft_skills", "experience", "projects", "certifications",
    "linkedin", "github", "career_goals",
]


def load_profile():
    with db() as c:
        r = c.execute("SELECT data FROM profile WHERE id=1").fetchone()
    base = {k: "" for k in PROFILE_FIELDS}
    if r:
        base.update(json.loads(r["data"]))
    return base


def save_profile(p):
    with db() as c:
        c.execute("INSERT OR REPLACE INTO profile(id,data) VALUES(1,?)", (json.dumps(p),))


def completion(p):
    return int(100 * sum(1 for k in PROFILE_FIELDS if str(p.get(k, "")).strip()) / len(PROFILE_FIELDS))


def save_doc(kind, title, content):
    with db() as c:
        c.execute("INSERT INTO docs(kind,title,content,created) VALUES(?,?,?,?)",
                  (kind, title, content, datetime.now().strftime("%Y-%m-%d %H:%M")))


# ---------------------------------------------------------------------- AI
def check_limit():
    today = date.today().isoformat()
    with db() as c:
        r = c.execute("SELECT n FROM usage WHERE day=?", (today,)).fetchone()
        n = r["n"] if r else 0
        if not PREMIUM and n >= DAILY_FREE_LIMIT:
            raise RuntimeError(f"Free daily limit of {DAILY_FREE_LIMIT} AI generations reached. Upgrade to Premium for more.")
        c.execute("INSERT OR REPLACE INTO usage(day,n) VALUES(?,?)", (today, n + 1))


def _model(json_mode):
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not set on the server.")
    genai.configure(api_key=key)
    cfg = {"temperature": 0.6}
    if json_mode:
        cfg["response_mime_type"] = "application/json"
    return genai.GenerativeModel(MODEL, system_instruction=SYSTEM, generation_config=cfg)


def ai_text(prompt):
    check_limit()
    try:
        return _model(False).generate_content(prompt).text.strip()
    except Exception as e:  # network / quota / safety
        raise RuntimeError(f"AI request failed: {e}")


def ai_json(prompt, required):
    """Ask for JSON and validate that every required key exists."""
    check_limit()
    last = None
    for _ in range(2):
        try:
            raw = _model(True).generate_content(prompt).text.strip()
            raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.M).strip()
            data = json.loads(raw)
            missing = [k for k in required if k not in data]
            if not missing:
                return data
            last = f"missing keys: {missing}"
        except Exception as e:
            last = str(e)
    raise RuntimeError(f"AI returned an invalid response ({last}). Please try again.")


def profile_text(p):
    return "\n".join(f"{k.replace('_', ' ').title()}: {v}" for k, v in p.items() if str(v).strip())


def guard_profile(p):
    if completion(p) < 40 or not p["full_name"].strip():
        st.warning("Please complete more of your Profile first (at least name plus key details).")
        st.stop()


def run(label, fn):
    """Run an AI call with spinner + error handling."""
    try:
        with st.spinner(label):
            return fn()
    except RuntimeError as e:
        st.error(str(e))
        return None


# --------------------------------------------------------------------- PDF
def safe(t):
    t = (t or "").replace("\u2022", "-").replace("\u2013", "-").replace("\u2014", "-")
    t = t.replace("\u2018", "'").replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')
    return t.encode("latin-1", "replace").decode("latin-1")


def fname(t):
    return re.sub(r"\W+", "_", t) + ".pdf"


def make_pdf(text, template="Classic (ATS)"):
    pdf = FPDF()
    pdf.set_margins(18, 16, 18)
    pdf.add_page()
    font, size = ("Helvetica", 10) if template != "Compact" else ("Helvetica", 9)
    for line in safe(text).splitlines():
        s = line.strip()
        if s.startswith("#"):
            pdf.set_font(font, "B", size + 3)
            if template == "Modern":
                pdf.set_text_color(37, 99, 235)
            pdf.multi_cell(0, 7, s.lstrip("# ").strip(), new_x="LMARGIN", new_y="NEXT")
            pdf.set_text_color(0, 0, 0)
        else:
            pdf.set_font(font, "", size)
            pdf.multi_cell(0, 5.2, s.replace("**", ""), new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def doc_actions(key, title, text, template="Classic (ATS)", kind=None):
    """Editable text area + copy-friendly box + save + PDF download."""
    edited = st.text_area("Edit", text, height=380, key=f"edit_{key}")
    c1, c2 = st.columns(2)
    if kind and c1.button("Save to library", key=f"save_{key}"):
        save_doc(kind, title, edited)
        st.success("Saved.")
    c2.download_button("Download PDF", make_pdf(edited, template), file_name=fname(title),
                       mime="application/pdf", key=f"pdf_{key}")
    with st.expander("Copy text"):
        st.code(edited, language=None)
    return edited


# ------------------------------------------------------------------ prompts
def resume_prompt(p, template, jd=""):
    base = (f"Write a professional, ATS-friendly resume in Markdown-style plain text (use '# ' for section headings, "
            f"'- ' for bullets). Style: {template}. Sections: Summary, Skills, Experience, Projects, Education, "
            f"Certifications (omit sections with no data). Start with the name and contact line.\n\nPROFILE:\n{profile_text(p)}")
    if jd:
        base += (f"\n\nTARGET JOB DESCRIPTION:\n{jd}\n\nTailor wording and ordering to this job, using its keywords ONLY where "
                 "the profile genuinely supports them. Do not add skills the candidate does not have.")
    return base


ANALYSIS_KEYS = ["job_title", "company", "required_skills", "qualifications", "experience_requirements",
                 "responsibilities", "ats_keywords", "preferred_qualifications"]
GAP_KEYS = ["matching_skills", "missing_skills", "required_qualifications", "learning_topics",
            "practical_projects", "roadmap"]


def analyze_jd(p, jd):
    return ai_json(
        f"Analyze this job description against the candidate.\n\nJOB:\n{jd}\n\nPROFILE:\n{profile_text(p)}\n\n"
        "Return JSON with keys: job_title (str), company (str, 'Unknown' if absent), required_skills (list), "
        "qualifications (list), experience_requirements (str), responsibilities (list), ats_keywords (list), "
        "preferred_qualifications (list), matching_skills (list), missing_skills (list), "
        "match_notes (str: transparent explanation of fit; do NOT predict hiring outcomes), "
        "match_percent (int 0-100: share of required skills the profile covers, not a hiring prediction).",
        ANALYSIS_KEYS + ["matching_skills", "missing_skills", "match_notes", "match_percent"])


def gap_report(p, jd):
    return ai_json(
        f"Skill gap analysis.\n\nJOB:\n{jd}\n\nPROFILE:\n{profile_text(p)}\n\nReturn JSON with keys: matching_skills (list), "
        "missing_skills (list), required_qualifications (list), learning_topics (list), practical_projects (list), "
        "roadmap (list of strings, ordered steps).", GAP_KEYS)


def render_list(title, items):
    st.markdown(f"**{title}**")
    if isinstance(items, str):
        items = [items]
    for i in items or ["-"]:
        st.markdown(f"- {i}")


def render_gap(g):
    a, b = st.columns(2)
    with a:
        render_list("Matching skills", g["matching_skills"])
        render_list("Required qualifications", g["required_qualifications"])
        render_list("Suggested projects", g["practical_projects"])
    with b:
        render_list("Missing skills", g["missing_skills"])
        render_list("Learning topics", g["learning_topics"])
        render_list("Roadmap", g["roadmap"])


def qa_prompt(p, role, jd, n):
    return (f"Create {n} likely interview questions for: {role}.\n"
            f"{'JOB DESCRIPTION:' + chr(10) + jd if jd else ''}\nPROFILE:\n{profile_text(p)}\n\n"
            "Return JSON: {\"questions\":[{\"category\":\"HR|Technical|Behavioral|Scenario\",\"question\":str,"
            "\"suggested_answer\":str (grounded only in the profile; use placeholders like [your result] where the profile lacks facts),"
            "\"explanation\":str}]}")


# -------------------------------------------------------------------- pages
def page_home(p):
    st.title("JobPilot")
    st.caption("Your AI Career Assistant")
    name = p["full_name"].split(" ")[0] if p["full_name"] else "there"
    st.subheader(f"Welcome, {name}")
    pc = completion(p)
    st.progress(pc / 100, text=f"Profile completion: {pc}%")
    with db() as c:
        n_docs = c.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
        n_apps = c.execute("SELECT COUNT(*) FROM apps").fetchone()[0]
        n_kits = c.execute("SELECT COUNT(*) FROM kits").fetchone()[0]
        recent = c.execute("SELECT kind,title,created FROM docs ORDER BY id DESC LIMIT 5").fetchall()
    a, b, c3 = st.columns(3)
    a.metric("Documents", n_docs)
    b.metric("Applications", n_apps)
    c3.metric("Kits", n_kits)
    st.info("Start with **Application Kit**: paste a job description and get CV, letter, email, "
            "LinkedIn message, interview prep and a skill-gap report in one go.")
    st.markdown("**Recent documents**")
    if not recent:
        st.write("Nothing yet.")
    for r in recent:
        st.write(f"- {r['title']} ({r['kind']}, {r['created']})")


def page_profile(p):
    st.header("Profile")
    with st.form("profile"):
        c1, c2 = st.columns(2)
        p["full_name"] = c1.text_input("Full name", p["full_name"])
        p["email"] = c2.text_input("Email", p["email"])
        p["phone"] = c1.text_input("Phone", p["phone"])
        p["location"] = c2.text_input("Location", p["location"])
        p["education"] = c1.text_input("Education (degree)", p["education"])
        p["university"] = c2.text_input("University", p["university"])
        p["graduation_year"] = c1.text_input("Graduation year", p["graduation_year"])
        p["linkedin"] = c2.text_input("LinkedIn URL", p["linkedin"])
        p["github"] = c1.text_input("GitHub URL", p["github"])
        p["technical_skills"] = st.text_area("Technical skills (comma separated)", p["technical_skills"])
        p["soft_skills"] = st.text_area("Soft skills", p["soft_skills"])
        p["experience"] = st.text_area("Work experience (role, company, dates, what you did)", p["experience"], height=150)
        p["projects"] = st.text_area("Projects", p["projects"], height=120)
        p["certifications"] = st.text_area("Certifications", p["certifications"])
        p["career_goals"] = st.text_area("Career goals", p["career_goals"])
        if st.form_submit_button("Save profile"):
            if p["email"] and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", p["email"]):
                st.error("Enter a valid email.")
            else:
                save_profile(p)
                st.success("Profile saved.")
    st.divider()
    if st.checkbox("I want to delete all my data"):
        if st.button("Delete everything", type="primary"):
            st.cache_data.clear()
            if os.path.exists(DB_PATH):
                os.remove(DB_PATH)
            init_db()
            st.success("All data deleted. Reload the page.")


def page_resume(p):
    st.header("Resume Generator")
    guard_profile(p)
    c1, c2 = st.columns(2)
    template = c1.selectbox("Template", TEMPLATES)
    title = c2.text_input("Resume title", "My Resume")
    jd = st.text_area("Customize for a job (optional): paste job description", height=140)
    if st.button("Generate resume", type="primary"):
        res = run("Writing your resume...", lambda: ai_text(resume_prompt(p, template, jd)))
        if res:
            st.session_state["resume"] = res
        if res and jd.strip():
            a = run("Checking fit...", lambda: ai_json(
                f"JOB:\n{jd}\n\nPROFILE:\n{profile_text(p)}\n\nRecommend improvements to the candidate's application. "
                "Return JSON: {\"improvements\":[str]}", ["improvements"]))
            st.session_state["resume_tips"] = a["improvements"] if a else []
    if "resume" in st.session_state:
        doc_actions("resume", title, st.session_state["resume"], template, kind="Resume")
        if st.session_state.get("resume_tips"):
            render_list("Recommended improvements", st.session_state["resume_tips"])


def page_cover(p):
    st.header("Cover Letter Generator")
    guard_profile(p)
    c1, c2 = st.columns(2)
    job = c1.text_input("Job title")
    company = c2.text_input("Company name")
    jd = st.text_area("Job description", height=160)
    if st.button("Generate cover letter", type="primary"):
        if not job or not company or not jd.strip():
            st.error("Job title, company and job description are required.")
        else:
            res = run("Writing...", lambda: ai_text(
                f"Write a personalized cover letter for the {job} role at {company}. Include: professional introduction, "
                f"relevant skills, relevant experience, genuine interest in the company, strong conclusion. "
                f"Max 350 words.\n\nJOB DESCRIPTION:\n{jd}\n\nPROFILE:\n{profile_text(p)}"))
            if res:
                st.session_state["cover"] = (res, f"Cover Letter - {company} - {job}")
    if "cover" in st.session_state:
        t, title = st.session_state["cover"]
        doc_actions("cover", title, t, kind="Cover Letter")


def page_messages(p):
    st.header("Application Messages")
    guard_profile(p)
    kind = st.selectbox("Message type", ["Job application email", "Recruiter message", "LinkedIn message",
                                         "Internship application", "Follow-up email", "Freelance proposal"])
    tone = st.radio("Tone", TONES, horizontal=True)
    ctx = st.text_area("Job / recipient context (role, company, job description, who you are writing to)", height=140)
    if st.button("Generate message", type="primary"):
        if not ctx.strip():
            st.error("Add some context first.")
        else:
            res = run("Writing...", lambda: ai_text(
                f"Write a {tone.lower()}-toned {kind}. Include a subject line when it is an email. Keep it concise.\n\n"
                f"CONTEXT:\n{ctx}\n\nPROFILE:\n{profile_text(p)}"))
            if res:
                st.session_state["msg"] = (res, kind)
    if "msg" in st.session_state:
        t, k = st.session_state["msg"]
        doc_actions("msg", k, t, kind="Message")


def page_interview(p):
    st.header("Interview Preparation")
    guard_profile(p)
    tab1, tab2 = st.tabs(["Question bank", "Mock interview"])
    with tab1:
        role = st.text_input("Job title")
        jd = st.text_area("Job description (optional)", height=120)
        if st.button("Generate questions", type="primary"):
            if not role.strip():
                st.error("Enter a job title.")
            else:
                d = run("Preparing questions...", lambda: ai_json(qa_prompt(p, role, jd, 12), ["questions"]))
                if d:
                    st.session_state["qa"] = d["questions"]
        for q in st.session_state.get("qa", []):
            with st.expander(f"[{q.get('category', '')}] {q.get('question', '')}"):
                st.markdown(f"**Suggested answer**\n\n{q.get('suggested_answer', '')}")
                st.markdown(f"**Why it works**\n\n{q.get('explanation', '')}")
    with tab2:
        if not PREMIUM:
            st.caption("Mock interviews are a Premium feature; enabled here for local testing.")
        role = st.text_input("Role to practice for", key="mock_role")
        if st.button("Start / restart mock interview"):
            if not role.strip():
                st.error("Enter a role.")
            else:
                d = run("Preparing...", lambda: ai_json(
                    f"Ask ONE interview question for a {role} candidate.\nPROFILE:\n{profile_text(p)}\n"
                    "Return JSON: {\"question\":str}", ["question"]))
                if d:
                    st.session_state["mock"] = {"role": role, "q": d["question"], "history": []}
        m = st.session_state.get("mock")
        if m:
            st.markdown(f"**Question:** {m['q']}")
            ans = st.text_area("Your answer", key=f"ans_{len(m['history'])}", height=140)
            if st.button("Submit answer"):
                if not ans.strip():
                    st.error("Write an answer first.")
                else:
                    d = run("Evaluating...", lambda: ai_json(
                        f"Role: {m['role']}\nQuestion: {m['q']}\nCandidate answer: {ans}\n\nPROFILE:\n{profile_text(p)}\n"
                        "Evaluate constructively. Return JSON: {\"score\":int 1-10,\"feedback\":str,\"improved_answer\":str "
                        "(do not invent facts), \"next_question\":str}", ["score", "feedback", "improved_answer", "next_question"]))
                    if d:
                        m["history"].append((m["q"], ans, d))
                        m["q"] = d["next_question"]
                        st.rerun()
            for q, a, d in reversed(m["history"]):
                with st.expander(f"Score {d['score']}/10 - {q[:70]}"):
                    st.markdown(f"**Your answer:** {a}")
                    st.markdown(f"**Feedback:** {d['feedback']}")
                    st.markdown(f"**Improved answer:** {d['improved_answer']}")


def page_jd(p):
    st.header("Job Description Analyzer")
    guard_profile(p)
    jd = st.text_area("Paste the job description", height=200)
    if st.button("Analyze", type="primary"):
        if len(jd.strip()) < 40:
            st.error("Paste a fuller job description.")
        else:
            d = run("Analyzing...", lambda: analyze_jd(p, jd))
            if d:
                st.session_state["jd_result"] = d
    d = st.session_state.get("jd_result")
    if d:
        st.subheader(f"{d['job_title']} - {d['company']}")
        st.progress(max(0, min(100, int(d["match_percent"]))) / 100,
                    text=f"Skill coverage: {d['match_percent']}% (profile vs. stated requirements; not a hiring prediction)")
        st.write(d["match_notes"])
        a, b = st.columns(2)
        with a:
            render_list("Required skills", d["required_skills"])
            render_list("Qualifications", d["qualifications"])
            render_list("Responsibilities", d["responsibilities"])
        with b:
            render_list("ATS keywords", d["ats_keywords"])
            render_list("Preferred qualifications", d["preferred_qualifications"])
            st.markdown(f"**Experience:** {d['experience_requirements']}")


def page_gap(p):
    st.header("Skill Gap Analyzer")
    guard_profile(p)
    jd = st.text_area("Paste the job description", height=200)
    if st.button("Analyze gaps", type="primary"):
        if len(jd.strip()) < 40:
            st.error("Paste a fuller job description.")
        else:
            g = run("Analyzing...", lambda: gap_report(p, jd))
            if g:
                st.session_state["gap"] = g
    if "gap" in st.session_state:
        render_gap(st.session_state["gap"])


def page_kit(p):
    st.header("Generate Complete Job Application Kit")
    guard_profile(p)
    st.caption("Step 1: your profile is used automatically. Step 2: paste the job description.")
    jd = st.text_area("Job description", height=220)
    if st.button("Generate kit", type="primary"):
        if len(jd.strip()) < 40:
            st.error("Paste a fuller job description.")
        else:
            kit = run("Building your kit (this takes a moment)...", lambda: build_kit(p, jd))
            if kit:
                st.session_state["kit"] = kit
    kit = st.session_state.get("kit")
    if not kit:
        return
    st.subheader(f"{kit['job_title']} at {kit['company']}")
    tabs = st.tabs(["CV", "Cover letter", "Email", "LinkedIn", "Interview Q&A", "Skill gaps", "Improve"])
    with tabs[0]:
        kit["cv"] = doc_actions("kit_cv", f"CV - {kit['company']}", kit["cv"], kind="Resume")
    with tabs[1]:
        kit["cover_letter"] = doc_actions("kit_cl", f"Cover Letter - {kit['company']}", kit["cover_letter"], kind="Cover Letter")
    with tabs[2]:
        kit["email"] = doc_actions("kit_em", f"Email - {kit['company']}", kit["email"], kind="Message")
    with tabs[3]:
        kit["linkedin"] = doc_actions("kit_li", f"LinkedIn - {kit['company']}", kit["linkedin"], kind="Message")
    with tabs[4]:
        for q in kit["interview"]:
            with st.expander(q.get("question", "")):
                st.markdown(q.get("suggested_answer", ""))
    with tabs[5]:
        render_gap(kit["gaps"])
    with tabs[6]:
        render_list("Suggestions", kit["improvements"])
    if st.button("Save entire kit to dashboard"):
        with db() as c:
            c.execute("INSERT INTO kits(company,job_title,data,created) VALUES(?,?,?,?)",
                      (kit["company"], kit["job_title"], json.dumps(kit), datetime.now().strftime("%Y-%m-%d %H:%M")))
            c.execute("INSERT INTO apps(company,job_title,applied_on,link,cv_used,status,interview_date,notes) "
                      "VALUES(?,?,?,?,?,?,?,?)",
                      (kit["company"], kit["job_title"], "", "", "Kit CV", "Interested", "", "Created from application kit"))
        st.success("Kit saved, and an 'Interested' entry was added to your tracker.")


def build_kit(p, jd):
    docs = ai_json(
        f"Create a complete job application kit.\n\nJOB DESCRIPTION:\n{jd}\n\nPROFILE:\n{profile_text(p)}\n\n"
        "Return JSON with keys: job_title (str), company (str), "
        "cv (str: ATS-friendly resume as plain text with '# ' headings and '- ' bullets, tailored, no invented facts), "
        "cover_letter (str, <=350 words), email (str, with Subject line), linkedin (str, <=90 words recruiter message), "
        "improvements (list of str: concrete suggestions, including any missing info the candidate should add).",
        ["job_title", "company", "cv", "cover_letter", "email", "linkedin", "improvements"])
    qa = ai_json(qa_prompt(p, docs["job_title"], jd, 10), ["questions"])
    gaps = gap_report(p, jd)
    docs["interview"] = qa["questions"]
    docs["gaps"] = gaps
    return docs


def page_tracker():
    st.header("Applications")
    with st.expander("Add application", expanded=False):
        with st.form("add_app", clear_on_submit=True):
            c1, c2 = st.columns(2)
            company = c1.text_input("Company")
            title = c2.text_input("Job title")
            applied = c1.date_input("Application date", date.today())
            link = c2.text_input("Job link")
            cv = c1.text_input("CV used")
            status = c2.selectbox("Status", STATUSES)
            interview = st.text_input("Interview date (optional, YYYY-MM-DD)")
            notes = st.text_area("Notes")
            if st.form_submit_button("Add"):
                if not company.strip() or not title.strip():
                    st.error("Company and job title are required.")
                else:
                    with db() as c:
                        c.execute("INSERT INTO apps(company,job_title,applied_on,link,cv_used,status,interview_date,notes) "
                                  "VALUES(?,?,?,?,?,?,?,?)",
                                  (company.strip(), title.strip(), applied.isoformat(), link, cv, status, interview, notes))
                    st.success("Added.")
    with db() as c:
        rows = c.execute("SELECT * FROM apps ORDER BY id DESC").fetchall()
    flt = st.selectbox("Filter", ["All"] + STATUSES)
    for r in rows:
        if flt != "All" and r["status"] != flt:
            continue
        with st.expander(f"{r['company']} - {r['job_title']}  [{r['status']}]"):
            st.write(f"Applied: {r['applied_on'] or '-'} | Interview: {r['interview_date'] or '-'} | CV: {r['cv_used'] or '-'}")
            if r["link"]:
                st.write(r["link"])
            st.write(r["notes"] or "")
            new = st.selectbox("Update status", STATUSES, index=STATUSES.index(r["status"]), key=f"st_{r['id']}")
            c1, c2 = st.columns(2)
            if c1.button("Save status", key=f"sv_{r['id']}"):
                with db() as c:
                    c.execute("UPDATE apps SET status=? WHERE id=?", (new, r["id"]))
                st.rerun()
            if c2.button("Delete", key=f"dl_{r['id']}"):
                with db() as c:
                    c.execute("DELETE FROM apps WHERE id=?", (r["id"],))
                st.rerun()


def page_library():
    st.header("Saved documents & kits")
    with db() as c:
        docs = c.execute("SELECT * FROM docs ORDER BY id DESC").fetchall()
        kits = c.execute("SELECT * FROM kits ORDER BY id DESC").fetchall()
    st.subheader("Documents")
    for d in docs:
        with st.expander(f"{d['title']} ({d['kind']}, {d['created']})"):
            st.text(d["content"])
            st.download_button("PDF", make_pdf(d["content"]), file_name=fname(d["title"]),
                               mime="application/pdf", key=f"ld_{d['id']}")
            if st.button("Delete", key=f"dd_{d['id']}"):
                with db() as c:
                    c.execute("DELETE FROM docs WHERE id=?", (d["id"],))
                st.rerun()
    st.subheader("Application kits")
    for k in kits:
        with st.expander(f"{k['job_title']} at {k['company']} ({k['created']})"):
            kit = json.loads(k["data"])
            st.markdown("**Cover letter**")
            st.text(kit["cover_letter"])
            st.markdown("**Email**")
            st.text(kit["email"])
            if st.button("Delete kit", key=f"dk_{k['id']}"):
                with db() as c:
                    c.execute("DELETE FROM kits WHERE id=?", (k["id"],))
                st.rerun()


# --------------------------------------------------------------------- main
def main():
    st.set_page_config(page_title="JobPilot", page_icon="🚀", layout="wide")
    init_db()
    p = load_profile()
    pages = {
        "Home": lambda: page_home(p),
        "Application Kit": lambda: page_kit(p),
        "Resume": lambda: page_resume(p),
        "Cover Letter": lambda: page_cover(p),
        "Messages": lambda: page_messages(p),
        "Interview Prep": lambda: page_interview(p),
        "Job Analyzer": lambda: page_jd(p),
        "Skill Gaps": lambda: page_gap(p),
        "Applications": page_tracker,
        "Library": page_library,
        "Profile": lambda: page_profile(p),
    }
    st.sidebar.title("JobPilot")
    st.sidebar.caption("Your AI Career Assistant")
    choice = st.sidebar.radio("Go to", list(pages))
    st.sidebar.caption("Plan: Premium" if PREMIUM else f"Plan: Free ({DAILY_FREE_LIMIT} AI generations/day)")
    pages[choice]()


if __name__ == "__main__":
    main()
