"""Fictional supplementary fee evidence; market labels stay separate."""
import unittest
from darwizzy_wirtzzy.context import qualify_fee
from darwizzy_wirtzzy.baseline import InputError

class FeeContextTests(unittest.TestCase):
    def setUp(self):
        self.player = dict(player_id='fictional-001', season='2024/25', club='Harbour FC', feature_cutoff_date='2025-05-25')
        self.transfer = dict(player_id='fictional-001', date='2025-08-03', type='permanent', origin='Harbour FC',
            destination='Northbank', currency='EUR', amount_eur='24000000', fee_status='known', basis='guaranteed',
            source='Fictional club announcement', identity_verified=True, record_verified=True)
    def fee(self, records=None, **changes):
        return qualify_fee(self.player, records if records is not None else [{**self.transfer, **changes}], '2025-09-01')
    def test_selects_first_after_cutoff_with_exact_identity_and_club(self):
        earlier = {**self.transfer, 'date':'2025-06-01', 'amount_eur':'12000000'}
        irrelevant = [{**self.transfer,'date':'2025-05-25'}, {**self.transfer,'date':'2025-09-02'},
            {**self.transfer,'player_id':'someone-else'}, {**self.transfer,'origin':'Another club'}, {**earlier,'type':'loan'}]
        fee=self.fee([self.transfer,*irrelevant,earlier,earlier])
        self.assertEqual((fee['amount_eur'],fee['transfer_date'],fee['elapsed_days']), ('12000000.00','2025-06-01',7))
        self.assertEqual(fee['basis'],'guaranteed')
    def test_missing_undisclosed_free_are_distinct(self):
        for state,status,amount in [('missing','unavailable',None),('undisclosed','undisclosed',None),('free','free','0.00')]:
            with self.subTest(state=state):
                fee=self.fee(fee_status=state,amount_eur='0')
                self.assertEqual((fee['status'],fee['amount_eur']),(status,amount))
        self.assertEqual(self.fee(amount_eur='0')['status'],'unavailable')
        self.assertEqual(self.fee(fee_status='free')['status'],'unavailable')
    def test_conflicts_unknown_currency_units_basis_or_identity_stay_unavailable(self):
        bad=[dict(currency='GBP'),dict(amount_eur='24m'),dict(amount_eur='NaN'),dict(amount_eur=24000000),
            dict(amount_eur='1e7'),dict(amount_eur='3.001'),dict(basis='estimated'),dict(identity_verified=False),
            dict(record_verified=False),dict(destination=''),dict(date='2025-02-30')]
        for changes in bad:
            with self.subTest(changes=changes): self.assertEqual(self.fee(**changes)['status'],'unavailable')
        self.assertIn('Conflicting', self.fee([self.transfer,{**self.transfer,'amount_eur':'500'}])['reason'])
    def test_no_later_price_substitution_for_first_missing_fee(self):
        first={**self.transfer,'date':'2025-06-01','fee_status':'missing','amount_eur':None}
        self.assertEqual(self.fee([first,self.transfer])['status'],'unavailable')
    def test_sources_reject_credential_urls_before_publication(self):
        for source in ['https://user:password@example.org/fee', 'https://example.org/fee?api_key=private',
                       'Source https://example.org/fee#token=private', 'http://example.org/fee']:
            with self.subTest(source=source), self.assertRaises(InputError):
                self.fee(source=source)
        self.assertEqual(self.fee(source='https://example.org/fee?player=fictional')['status'],'known')

    def test_addons_and_date_limits(self):
        self.assertEqual(self.fee(basis='total_including_addons')['basis'],'total_including_addons')
        with self.assertRaises(InputError): qualify_fee(self.player,[], '2024-01-01')
        self.assertEqual(self.fee([])['status'],'unavailable')
        self.assertEqual(self.fee(type='loan')['status'],'unavailable')
        self.assertEqual(self.fee(origin='Harbor FC')['status'],'unavailable')

if __name__ == '__main__': unittest.main()
