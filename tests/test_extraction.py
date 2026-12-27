from datetime import date

import pytest

from backend.backfill import is_truncated
from backend.extraction import extract_data, extract_total, parse_amount


@pytest.mark.parametrize('raw,value', [('1.234,56', 1234.56), ('1,234.56', 1234.56), ('12,50', 12.5), ('0.55', .55)])
def test_parse_amount(raw, value):
    assert parse_amount(raw) == value


@pytest.mark.parametrize('text,value', [
    ('Za plačilo (EUR): 66,66', 66.66),
    ('Za plačilo skupaj EUR: ***11,11', 11.11),
    ('SKUPAJ ZA PLA!ILO EUR 22,22', 22.22),
    ('Skupaj za plačilo EUR: 1.234,56 €', 1234.56),
    ('ZA PLAČILO EUR 33,33\nPlačilo z dobroimetjem EUR 11,11\nOstane za plačilo EUR 22,22', 33.33),
    ('5,55 € popust\n44,44 € Skupaj znesek računa z DDV', 44.44),
    ('***55,55', 55.55),
    ('Osnovni kapital: 12.345.678,90 EUR', None),
    ('Datum: 01.02.2020', None),
    ('Skupaj: 77,77', None),
])
def test_total(text, value):
    assert extract_total(text) == value


@pytest.mark.parametrize('text,filename,issued,due', [
    ('Datum računa: 01.06.2020\nRok plačila računa: 20.06.2020', 'a.pdf', '2020-06-01', '2020-06-20'),
    ('Novo mesto, 05. 01. 2020\n77,77 € 25. 01. 2020', 'a.pdf', '2020-01-05', '2020-01-25'),
    ('Datum: 01.01.2010\nNovo mesto, 05. 01. 2020\n8,88 € 25. 01. 2020', 'a.pdf', '2020-01-05', '2020-01-25'),
    ('D: atum računa: Mesto, 03.04.2020\nRok pla!ila: 23.04.2020', 'a.pdf', '2020-04-03', '2020-04-23'),
    ('Datum rojstva: 01.01.2001', '2020-07-07.jpg', '2020-07-07', None),
    ('NOVAK MESTO, 09.09.2020\nna podlagi pravilnika z dne 01.01.2019, izdajamo', 'a.pdf', '2020-09-09', None),
    ('Datum: 31.02.2020', 'a.pdf', None, None),
    ('Datum: 01.01.2099', 'a.pdf', None, None),
])
def test_dates(text, filename, issued, due):
    data = extract_data(text, filename)
    assert (data.get('document_date'), data.get('due_date')) == (issued, due)
    assert date.fromisoformat(issued) if issued else True


def test_truncated_amounts():
    assert is_truncated(678.90, 'kapital 12.345.678,90 EUR')
    assert is_truncated(234.56, 'Skupaj 1.234,56 €')
    assert not is_truncated(234.56, 'Skupaj 1.234,56 € in 234,56 €')
    assert not is_truncated(50.0, 'Skupaj 50,00 €')


def test_empty():
    assert extract_data(None) == {}


def test_payslip_payout():
    slip = ('306 NETO IZPLAČILO 1 0 0 ,0 0 1 .1 1 1 ,1 1\n400 SKUPAJ DODATKI 2 2 2 ,2 2\n'
            '510 OD ZA IZPLAČILO %s\nPrispevki iz bruto Osnova Stopnja Obračunani Za plačilo\n'
            '1 Prisp.iz OD 2 .2 2 2 ,2 2 1 0 ,0 0 0\n')
    assert extract_data(slip % '1 .2 3 4 ,5 6')['total'] == 1234.56
    assert extract_data(slip % '      1 . 3 3 3 , 3 3 ')['total'] == 1333.33
    assert extract_data(slip % '4 4 4 ,4 4')['total'] == 444.44
