"""Read-only YouTube API helpers. Never return or log access tokens."""
from datetime import date, timedelta
import httpx

DATA = 'https://youtube.googleapis.com/youtube/v3/'
REPORTS = 'https://youtubeanalytics.googleapis.com/v2/reports'


def date_range(start: str, end: str):
    a, b = date.fromisoformat(start), date.fromisoformat(end)
    if a > b or b > date.today() or (b-a).days > 366:
        raise ValueError('Choose a valid past date range of at most 367 days.')
    return a.isoformat(), b.isoformat()


async def get_json(client, url, params=None):
    try:
        r = await client.get(url, params=params)
    except httpx.RequestError:
        raise RuntimeError('Google API connection failed.') from None
    if r.status_code != 200:
        raise RuntimeError(f'Google API returned HTTP {r.status_code}. Check authorization, API quota, and report availability.')
    return r.json()


async def channel(client):
    return await get_json(client, DATA+'channels', {'part':'snippet,statistics,contentDetails','mine':'true','maxResults':50})


async def report(client, start, end, kind='daily', video_id=None):
    start, end = date_range(start, end)
    p = {'ids':'channel==MINE','startDate':start,'endDate':end}
    metrics = 'views,estimatedMinutesWatched,averageViewDuration,subscribersGained,subscribersLost'
    if kind == 'daily':
        p.update(metrics=metrics, dimensions='day', sort='day')
    elif kind == 'top':
        p.update(metrics='views,estimatedMinutesWatched,averageViewDuration',dimensions='video',sort='-views',maxResults=25)
    elif kind == 'revenue':
        p.update(metrics='estimatedRevenue',dimensions='day',sort='day',currency='INR')
    elif kind == 'retention':
        import re
        if not video_id or not re.fullmatch(r'[A-Za-z0-9_-]{11}',video_id):
            raise ValueError('A valid YouTube video ID is required.')
        p.update(metrics='audienceWatchRatio,relativeRetentionPerformance',dimensions='elapsedVideoTimeRatio',filters='video=='+video_id)
    else:
        raise ValueError('Unsupported report.')
    data = await get_json(client, REPORTS, p)
    return {'requested_start':start,'requested_end':end,'report':data,'note':'Missing rows are not zero. YouTube reports can be delayed. Revenue is estimated, not a bank payout.'}
