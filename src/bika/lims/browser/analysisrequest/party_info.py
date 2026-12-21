# -*- coding: utf-8 -*-
"""Freeze available organisation details without inventing tax/quantity data."""
from bika.lims import api


def party(obj):
    def field(name):
        method=getattr(obj,name,None) if obj is not None else None
        return method() if callable(method) else None
    address=field('getPhysicalAddress') or field('getPostalAddress') or {}
    if not isinstance(address,dict):address={}
    street = api.safe_unicode(address.get('address', '') or '').strip()
    # Complete addresses sometimes start with the province and county already.
    prefix_parts = {part.strip() for part in street.split(u'،', 2)[:2]}
    parts = []
    for key in ('state', 'district', 'city'):
        locality = api.safe_unicode(address.get(key, '') or '').strip()
        if locality and not any(prefix + locality in prefix_parts
                                for prefix in (u'', u'استان ', u'شهرستان ', u'شهر ')):
            parts.append(locality)
    parts.append(street)
    return dict(address=u'، '.join(v for i,v in enumerate(parts) if v and v not in parts[:i]),
        postal_code=api.safe_unicode(address.get('zip','') or address.get('postal_code','') or ''),
        phone=api.safe_unicode(field('getPhone') or ''),tax_id=api.safe_unicode(field('getTaxNumber') or ''))


def snapshot(sample):
    seller=party(getattr(api.get_senaite_setup(),'laboratory',None));buyer=party(sample.getClient())
    result={}
    for prefix,values in (('seller',seller),('buyer',buyer)):
        for key,value in values.items():result[prefix+'_'+key]=value
    return result
