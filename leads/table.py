"""Filtering the lead table and exporting it to CSV."""

import csv

from django.db.models import Q

from .models import Lead

PER_PAGE = 25
SEARCHED_FIELDS = ['name', 'category', 'phone', 'website', 'address', 'city']
CSV_HEADINGS = [
    'Name', 'Category', 'Phone', 'Website', 'Address', 'City', 'Rating',
    'Status', 'Closed', 'Google Maps',
]


def read_filters(params):
    """The filter values from the page address (?city=...&status=...)."""
    return {
        'q': params.get('q', '').strip(),
        'city': params.get('city', ''),
        'status': params.get('status', ''),
        'has_phone': params.get('has_phone') == 'on',
        'has_website': params.get('has_website') == 'on',
    }


def apply_filters(leads, filters):
    if filters['q']:
        match = Q()
        for field in SEARCHED_FIELDS:
            match |= Q(**{f'{field}__icontains': filters['q']})
        leads = leads.filter(match)
    if filters['city']:
        leads = leads.filter(city=filters['city'])
    if filters['status'] in Lead.Status.values:
        leads = leads.filter(status=filters['status'])
    if filters['has_phone']:
        leads = leads.exclude(phone='')
    if filters['has_website']:
        leads = leads.exclude(website='')
    return leads


def safe_cell(value):
    """Stop a spreadsheet running a cell as a formula.

    A leading tab makes Excel treat the cell as plain text and is not visible.
    """
    if value.lstrip().startswith(('=', '+', '-', '@')) or value.startswith(('\t', '\r')):
        return '\t' + value
    return value


def write_csv(output, leads):
    # The byte-order mark tells Excel the file is UTF-8 (Hindi, Odia, ...).
    output.write('﻿')
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    writer.writerow(CSV_HEADINGS)
    for lead in leads:
        # Phones always get the tab, so Excel never turns them into numbers.
        phone = '\t' + lead.phone if lead.phone else ''
        row = [
            lead.name, lead.category, None, lead.safe_website, lead.address, lead.city,
            '' if lead.rating is None else str(lead.rating),
            lead.get_status_display(),
            'Yes' if lead.permanently_closed else '',
            lead.safe_maps_url,
        ]
        row = [phone if cell is None else safe_cell(cell) for cell in row]
        writer.writerow(row)
