"""The Approval desk behind a sign-in page, for one shop or many (block 12).

    streamlit run online.py

Make the logins first: python -m marlo.shops --help
"""

import streamlit as st
from starlette.middleware import Middleware

from marlo import settings
from marlo.online import ROUTES, Gate
from marlo.records.build import ensure

settings.load()
ensure(settings.database())
app = st.App("approval_desk.py", routes=ROUTES, middleware=[Middleware(Gate)])
