import unittest, httpx
from youtube_api import date_range, report

class Tests(unittest.IsolatedAsyncioTestCase):
    def test_dates(self):
        with self.assertRaises(ValueError): date_range('2025-02-02','2025-01-01')
    async def test_daily(self):
        def handler(req):
            self.assertEqual(req.method,'GET')
            self.assertEqual(req.url.params['ids'],'channel==MINE')
            self.assertEqual(req.url.params['dimensions'],'day')
            return httpx.Response(200,json={'rows':[]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            self.assertEqual((await report(c,'2025-01-01','2025-01-03'))['report']['rows'],[])
    async def test_revenue(self):
        def handler(req):
            self.assertEqual(req.url.params['currency'],'INR')
            self.assertEqual(req.url.params['metrics'],'estimatedRevenue')
            return httpx.Response(200,json={'rows':[]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            await report(c,'2025-01-01','2025-01-03','revenue')
    async def test_errors(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req:httpx.Response(403,json={}))) as c:
            with self.assertRaises(RuntimeError): await report(c,'2025-01-01','2025-01-03')
            with self.assertRaises(ValueError): await report(c,'2025-01-01','2025-01-03','retention','bad')
if __name__=='__main__': unittest.main()
