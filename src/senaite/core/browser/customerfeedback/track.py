# -*- coding: utf-8 -*-
#
# Public "track my request" page (Tandis / TPPC). A customer enters the tracking
# number they received when submitting a complaint / support request / survey,
# plus the client name they used, and sees the current status and the lab's
# response. Read with elevated privileges but only safe fields are exposed, and
# the client name must match to avoid trivial enumeration. Bilingual (fa/en).

from Products.CMFCore.utils import getToolByName
from Products.Five.browser import BrowserView
from Products.Five.browser.pagetemplatefile import ViewPageTemplateFile

from bika.lims import api
from bika.lims.api import safe_unicode
from .common import PublicCustomerMixin
from senaite.core.browser.publicforms import text, InvalidInput, RateLimiter
from ZODB.POSException import ConflictError
from six.moves.urllib.parse import urlencode
from senaite.core.browser.payment.presentation import can_download_proforma
from senaite.core.browser.payment.presentation import download_proforma
from senaite.core.browser.payment.presentation import get_proforma_line
from senaite.core.browser.payment.presentation import proforma_total
from senaite.core.browser.payment import zarinpal

TRACK_LIMITER = RateLimiter()

TYPES = ("Complaint", "SupportRequest", "Survey", "SampleRequest")

STATE_LABELS = {
    "received": {"fa": u"دریافت‌شده", "en": u"Received"},
    "in_progress": {"fa": u"در حال بررسی", "en": u"In progress"},
    "resolved": {"fa": u"حل‌شده", "en": u"Resolved"},
    "closed": {"fa": u"بسته", "en": u"Closed"},
    "active": {"fa": u"ثبت‌شده", "en": u"Submitted"},
}

TYPE_LABELS = {
    "Complaint": {"fa": u"شکایت", "en": u"Complaint"},
    "SupportRequest": {"fa": u"درخواست پشتیبانی", "en": u"Support request"},
    "Survey": {"fa": u"نظرسنجی رضایت", "en": u"Satisfaction survey"},
    "SampleRequest": {"fa": u"درخواست آزمون", "en": u"Test request"},
}

LABELS = {
    "fa": {
        "title": u"پیگیری درخواست",
        "intro": u"شمارهٔ پیگیری و نام مشتری‌ای که هنگام ثبت وارد کردید را بنویسید.",
        "tracking": u"شمارهٔ پیگیری",
        "client": u"نام مشتری / شرکت",
        "track": u"پیگیری",
        "type": u"نوع",
        "subject": u"موضوع",
        "status": u"وضعیت",
        "sample": u"شناسهٔ نمونهٔ ثبت‌شده",
        "response": u"پاسخ آزمایشگاه",
        "no_response": u"هنوز پاسخی ثبت نشده است.",
        "results_ready": u"نمونهٔ شما ثبت و در حال انجام است. گزارش نتایج پس از "
                         u"تکمیل، از سوی آزمایشگاه ارسال می‌شود.",
        "report_sent": u"گزارش نتایج صادر شده است. برای دریافت نسخهٔ گزارش با آزمایشگاه هماهنگ کنید.",
        "st_testing": u"در حال انجام آزمون",
        "st_published": u"گزارش صادر شد",
        "not_found": u"درخواستی با این شمارهٔ پیگیری و نام مشتری یافت نشد.",
        "submit_link": u"ثبت درخواست جدید",
        "proforma": u"دانلود PDF پیش‌فاکتور",
        "proforma_separate": u"مبلغ پیش‌فاکتور جدا از مبلغ قابل پرداخت این درخواست است.",
        "private_link": u"برای دسترسی به پیش‌فاکتور و گزینه‌های پرداخت، از لینک خصوصی پیگیری یا کد داخل آن استفاده کنید.",
        "proforma_unavailable": u"پیش‌فاکتور برای این درخواست در دسترس نیست.",
    },
    "en": {
        "title": u"Track your request",
        "intro": u"Enter the tracking number and the client name you used when submitting.",
        "tracking": u"Tracking number",
        "client": u"Client / company name",
        "track": u"Track",
        "type": u"Type",
        "subject": u"Subject",
        "status": u"Status",
        "sample": u"Registered sample ID",
        "response": u"Laboratory response",
        "no_response": u"No response has been recorded yet.",
        "results_ready": u"Your sample has been registered and is being "
                         u"processed. The results report will be sent by the "
                         u"laboratory once complete.",
        "report_sent": u"The results report has been issued. Please contact the laboratory to receive your copy.",
        "st_testing": u"Testing in progress",
        "st_published": u"Report issued",
        "not_found": u"No request found for this tracking number and client name.",
        "submit_link": u"Submit a new request",
        "proforma": u"Download pro forma invoice (PDF)",
        "proforma_separate": u"The pro forma invoice amount is separate from the amount payable for this request.",
        "private_link": u"Use the private tracking link or its access code to access the pro forma invoice and payment options.",
        "proforma_unavailable": u"The pro forma invoice is unavailable for this request.",
    },
}


class TrackRequestView(PublicCustomerMixin, BrowserView):
    template = ViewPageTemplateFile("templates/track.pt")

    def __call__(self):
        self.lang = self._lang()
        self.labels = LABELS.get(self.lang, LABELS["en"])
        self.is_rtl = self.lang == "fa"
        self.result = None
        self.not_found = False
        self.error = u''
        self.tracking_id = self.client_name = self.token = u''
        self.request.response.setHeader('Cache-Control', 'no-store, private')
        self.request.response.setHeader('Pragma', 'no-cache')
        self.request.response.setHeader('Referrer-Policy', 'no-referrer')
        try:
            self.tracking_id = text(self.request.get('tracking'), 128)
            self.client_name = text(self.request.get('client_name'), 512)
            self.token = text(self.request.get('token'), 128)
            text(self.request.get('track'), 8)
        except InvalidInput:
            self.request.response.setStatus(400)
            self.error = u'شمارهٔ پیگیری یا اطلاعات واردشده معتبر نیست.' if self.lang == 'fa' else u'Invalid tracking input.'
            return self.template()
        if self.token or self.request.get('track'):
            client = self.request.environ.get('HTTP_X_TPPC_CLIENT_IP') or self.request.environ.get('REMOTE_ADDR') or 'unknown'
            if not isinstance(client, basestring) or len(client) > 128: client = 'unknown'
            if not TRACK_LIMITER.allow(client):
                self.request.response.setStatus(429)
                self.request.response.setHeader('Retry-After', '600')
                self.error = u'تعداد پیگیری‌ها زیاد است؛ ده دقیقه بعد دوباره تلاش کنید.' if self.lang == 'fa' else u'Too many lookups. Please try again in ten minutes.'
                return self.template()
        if self.request.get('download') == 'proforma':
            if self.token and self.request.get('REQUEST_METHOD', 'GET') == 'GET':
                obj = self._find_by_token()
                if obj is not None:
                    with api.security.as_privileged_user():
                        amount = self._payment_amount(obj)
                        if api.get_portal_type(obj) == 'SampleRequest' and can_download_proforma(obj, amount):
                            return download_proforma(obj, amount, self.request.response)
            self.request.response.setStatus(404)
            self.error = self.labels['proforma_unavailable']
        elif self.token:
            obj = self._find_by_token()
            if obj is None:
                self.not_found = True
            else:
                with api.security.as_privileged_user():
                    self.result = self._to_result(obj)
        elif self.request.get("track"):
            self._lookup()
        return self.template()

    def _containers(self, setup):
        """Customer-care and sample-intake registers (whichever exist)."""
        for name in ("customercare", "sampleintake"):
            container = setup.get(name)
            if container is not None:
                yield container

    def _find_by_token(self):
        try:
            with api.security.as_privileged_user():
                setup = api.get_senaite_setup()
                for container in self._containers(setup):
                    for obj in container.objectValues():
                        if api.get_portal_type(obj) not in TYPES:
                            continue
                        stored = safe_unicode(
                            getattr(obj, "access_token", "") or "").strip()
                        if stored and stored == safe_unicode(self.token):
                            return obj
        except ConflictError:
            raise
        except Exception:
            return None

    def _lang(self):
        try:
            ltool = getToolByName(self.context, "portal_languages")
            lang = (ltool.getPreferredLanguage() or "fa").split("-")[0].lower()
        except Exception:
            lang = "fa"
        return lang if lang in LABELS else "en"

    def _lookup(self):
        if not self.tracking_id:
            self.not_found = True
            return
        try:
            with api.security.as_privileged_user():
                setup = api.get_senaite_setup()
                # First treat the entered value as an access token: this works
                # regardless of the object id (which may be non-ascii) and needs
                # no client name, so a customer can paste the code from the link.
                key = safe_unicode(self.tracking_id)
                for container in self._containers(setup):
                    for obj in container.objectValues():
                        if api.get_portal_type(obj) not in TYPES:
                            continue
                        stored = safe_unicode(
                            getattr(obj, "access_token", "") or "").strip()
                        if stored and stored == key:
                            self.token = stored
                            self.result = self._to_result(obj)
                            return
                # Otherwise, match the tracking code (attribute) or the object
                # id (+ client-name check below).
                obj = None
                for container in self._containers(setup):
                    for cand in container.objectValues():
                        if api.get_portal_type(cand) not in TYPES:
                            continue
                        tc = safe_unicode(
                            getattr(cand, "tracking_code", "") or "").strip()
                        if tc and tc == key:
                            obj = cand
                            break
                    if obj is not None:
                        break
                    candidate = container.get(self.tracking_id)
                    if candidate is not None:
                        obj = candidate
                        break
                if obj is None or api.get_portal_type(obj) not in TYPES:
                    self.not_found = True
                    return
                # Normalise both sides to unicode before comparing: request
                # params come back as UTF-8 bytestrings under Py2 while the
                # stored value is unicode, so a naive compare fails for Persian.
                stored_client = safe_unicode(
                    getattr(obj, "client_name", "") or "").strip()
                input_client = safe_unicode(self.client_name or "").strip()
                # Require the client name to match (case-insensitive) unless the
                # stored record has no client name at all.
                if not stored_client or not input_client or input_client.lower() != stored_client.lower():
                    self.not_found = True
                    return
                self.result = self._to_result(obj)
        except ConflictError:
            raise
        except Exception:
            self.not_found = True

    def _resolve_sample(self, obj):
        """Return the Sample (AnalysisRequest) created from this request, or
        None. Prefer the stored UID; fall back to a catalog lookup by id for
        older records created before the UID was stored."""
        uid = safe_unicode(getattr(obj, "created_sample_uid", "") or "").strip()
        if uid:
            sample = api.get_object_by_uid(uid, default=None)
            if sample is not None:
                return sample
        sample_id = safe_unicode(getattr(obj, "created_sample_id", "") or "")
        if not sample_id:
            return None
        try:
            from senaite.core.catalog import SAMPLE_CATALOG
            for brain in api.search({"portal_type": "AnalysisRequest"},
                                    SAMPLE_CATALOG):
                if safe_unicode(api.get_id(brain)) == sample_id:
                    return api.get_object(brain)
        except Exception:
            pass
        return None

    def _report_issued(self, sample):
        """True if the lab has already published a report for this sample.
        Uses the publication date (set on publish) so it stays true even after
        the sample is later dispatched ("sent"), which changes the review
        state away from 'published'."""
        try:
            getdp = getattr(sample, "getDatePublished", None)
            if callable(getdp) and getdp():
                return True
        except Exception:
            pass
        return api.get_review_status(sample) in ("published", "dispatched")

    def _payment_amount(self, obj):
        try:
            return int(getattr(obj, "payment_amount", 0) or 0)
        except (ValueError, TypeError, OverflowError):
            return 0

    def _to_result(self, obj):
        pt = api.get_portal_type(obj)
        state = api.get_review_status(obj)
        if pt == "Complaint":
            response = getattr(obj, "customer_response", "") or ""
        elif pt in ("SupportRequest", "SampleRequest"):
            response = getattr(obj, "response", "") or ""
        else:
            response = ""

        status_label = STATE_LABELS.get(state, {}).get(self.lang, state)

        # For a test request that reception already converted, surface the
        # registered sample id and reflect the *sample's* real state, so the
        # customer sees "report issued" once the lab publishes it (rather than
        # the request's own workflow state, which does not track that).
        sample_id = safe_unicode(getattr(obj, "created_sample_id", "") or "")
        message = u""
        if sample_id:
            sample = self._resolve_sample(obj)
            if sample is not None:
                sample_state = api.get_review_status(sample)
                if sample_state in ("cancelled", "invalid", "rejected"):
                    status_label = (u"نمونه نیازمند پیگیری است" if self.lang == "fa"
                                    else u"Sample requires follow-up")
                    message = (u"برای بررسی وضعیت نمونه با آزمایشگاه تماس بگیرید."
                               if self.lang == "fa" else u"Contact the laboratory about your sample.")
                elif self._report_issued(sample):
                    message = self.labels["report_sent"]
                    status_label = self.labels["st_published"]
                elif sample_state == "sample_due":
                    status_label = (u"در انتظار دریافت نمونه" if self.lang == "fa"
                                    else u"Awaiting sample receipt")
                    message = (u"اگر نمونه را تحویل داده‌اید، وضعیت دریافت را از آزمایشگاه پیگیری کنید."
                               if self.lang == "fa" else u"If you delivered the sample, check receipt with the laboratory.")
                elif sample_state in ("to_be_verified", "verified"):
                    status_label = (u"در مرحله بررسی نتایج" if self.lang == "fa"
                                    else u"Results under review")
                elif sample_state == "sample_received":
                    status_label = (u"نمونه دریافت شد" if self.lang == "fa"
                                    else u"Sample received")

        # payment info (online Zarinpal payment for sample-requests)
        pay_amount = self._payment_amount(obj)
        pay_paid = bool(getattr(obj, "payment_paid", False))
        token = safe_unicode(getattr(obj, "access_token", "") or "").strip()
        private_access = bool(token and self.token == token)
        proforma_available = pt == "SampleRequest" and bool(token) and can_download_proforma(obj, pay_amount)
        pay_available = bool(token and pay_amount >= 1000 and not pay_paid and zarinpal.is_configured())
        pay_url = u""
        proforma_url = u""
        if private_access and pay_available:
            pay_url = u"%s/@@pay?token=%s" % (
                api.get_url(api.get_portal()), token)
        if private_access and proforma_available:
            query = urlencode({"token": token.encode("utf-8"), "download": "proforma"})
            proforma_url = u"%s/@@track-request?%s" % (api.get_url(api.get_portal()), query)
        line = get_proforma_line(obj)
        separate_amount = bool(proforma_url and line and pay_amount
                               and proforma_total(line) != pay_amount)
        pay_ref = safe_unicode(getattr(obj, "payment_ref", "") or "")
        if getattr(obj, "bank_payment", None) and not private_access:
            pay_ref = u""

        return {
            "type": TYPE_LABELS.get(pt, {}).get(self.lang, pt),
            "subject": safe_unicode(getattr(obj, "title", "")
                                    or api.get_title(obj)),
            "status": status_label,
            "response": safe_unicode(response),
            "sample_id": sample_id,
            "message": message,
            "pay_amount": pay_amount,
            "pay_amount_fmt": u"{:,}".format(pay_amount) if pay_amount else u"",
            "pay_paid": pay_paid,
            "pay_ref": pay_ref,
            "pay_url": pay_url,
            "proforma_url": proforma_url,
            "proforma_separate": separate_amount,
            "private_link_required": not private_access and (proforma_available or pay_available),
            "pay_available": pay_available,
        }
