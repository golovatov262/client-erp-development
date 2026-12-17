import unittest
from backend.nbki_event23_xml import validate_payment_totals

class PaymentTotalsTests(unittest.TestCase):
    def payment(self):
        return dict(amount='10000',principal='2862.77',interest='7137.23',penalty='0',cumulative=dict(amount='253519.89',principal='60238.33',interest='193268.77',penalty='12.79'))
    def test_corrected_real_values(self):validate_payment_totals(self.payment())
    def test_reject_original_last_payment(self):
        p=self.payment();p['interest']='5975.18'
        with self.assertRaisesRegex(ValueError,'ФЛ_28.2'):validate_payment_totals(p)
    def test_reject_original_cumulative(self):
        p=self.payment();p['cumulative']['interest']='192106.72'
        with self.assertRaisesRegex(ValueError,'ФЛ_28.6'):validate_payment_totals(p)
    def test_invalid_and_missing_are_not_zero(self):
        for v in (None,'NaN','Infinity','-1'):
            p=self.payment();p['penalty']=v
            with self.subTest(v=v),self.assertRaises(ValueError):validate_payment_totals(p)
        p=self.payment();del p['amount']
        with self.assertRaises(ValueError):validate_payment_totals(p)
    def test_exact_serialized_cents(self):
        p=self.payment();p.update(amount='0.01',principal='0.005',interest='0.005',penalty='0')
        with self.assertRaises(ValueError):validate_payment_totals(p)

if __name__=='__main__':unittest.main()
