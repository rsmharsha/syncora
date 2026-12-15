"""Knowledge base: how-to articles, known issues written from approved RCAs, and the generated documents."""
import streamlit as st

from app_pages.common import show_flash, strip_html_comments
from syncora import config
from syncora.db import query_df

st.title("Knowledge base")
st.caption("Manual how-to articles plus 'Known issue' articles written automatically from approved RCAs. "
           "The AI investigator searches the same articles with its search_kb tool.")
show_flash()

articles_tab, docs_tab = st.tabs(["Articles", "Generated documents (docs/)"])

with articles_tab:
    kb = query_df("SELECT article_id, title, feature, tags, source, updated_at, body FROM kb_articles "
                  "ORDER BY source DESC, article_id")
    query = st.text_input("Search", placeholder="an error code or a symptom, e.g. PLN-003 or pack size")
    if query:   # same idea as the investigator's search_kb: count keyword hits, title and tags weigh more
        words = [w.lower() for w in query.split() if len(w) > 2] or [query.lower()]
        text = kb.title.str.lower() * 3 + " " + kb.tags.fillna("").str.lower() * 2 + " " + kb.body.str.lower()
        kb["score"] = [sum(t.count(w) for w in words) for t in text]
        kb = kb[kb.score > 0].sort_values("score", ascending=False)
    st.caption(f"{len(kb)} article(s)")
    if not kb.empty:
        st.dataframe(kb[["article_id", "title", "feature", "source", "updated_at"]], hide_index=True,
                     use_container_width=True)
        labels = dict(zip(kb.article_id, kb.article_id + " - " + kb.title))
        pick = st.selectbox("Read article", list(labels), format_func=labels.get)
        article = kb.set_index("article_id").loc[pick]
        with st.container(border=True):
            st.caption(f"{article.source} · feature {article.feature} · tags: {article.tags}")
            st.markdown(strip_html_comments(article.body))

with docs_tab:
    folders = {"RCA reports": config.RCA_DIR, "Runbooks": config.RUNBOOK_DIR, "Bug reports": config.BUG_REPORT_DIR}
    kind = st.segmented_control("Type", list(folders), default="RCA reports")
    folder = folders.get(kind or "RCA reports")
    files = sorted(folder.glob("*.md"), reverse=True) if folder.exists() else []
    if not files:
        st.info(f"No {kind.lower() if kind else 'documents'} yet. They are written when you approve an AI "
                f"investigation on the Tickets page.")
    else:
        doc = st.selectbox("Document", files, format_func=lambda p: p.name)
        st.caption(doc.relative_to(config.ROOT).as_posix() if doc.is_relative_to(config.ROOT) else str(doc))
        with st.container(border=True):
            st.markdown(strip_html_comments(doc.read_text(encoding="utf-8")))
