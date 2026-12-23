"""Private cloud MCP starter; OAuth and explicit owner allowlist required."""
import os, logging, re
from contextlib import asynccontextmanager
import httpx
from cryptography.fernet import Fernet
from fastmcp import FastMCP
from fastmcp.server.auth.providers.google import GoogleProvider
from fastmcp.server.dependencies import get_access_token
from key_value.aio.stores.redis import RedisStore
from key_value.aio.wrappers.encryption import FernetEncryptionWrapper
from youtube_api import channel, report

logging.getLogger('httpx').setLevel(logging.WARNING)
logging.getLogger('httpcore').setLevel(logging.WARNING)
OWNER = os.environ['OWNER_EMAIL'].strip().casefold()
BASE = os.environ['BASE_URL'].rstrip('/')
REDIS = os.environ['REDIS_URL']
if not OWNER or not BASE.startswith('https://') or not REDIS.startswith('rediss://'):
    raise RuntimeError('Set owner email, HTTPS base URL and TLS Redis URL.')
CALLBACK = os.environ['CHATGPT_REDIRECT_URI']
if not re.fullmatch(r'https://chatgpt[.]com/(?:connector_platform_oauth_redirect|connector/oauth/[A-Za-z0-9_-]+)', CALLBACK):
    raise RuntimeError('Configure the exact HTTPS callback from ChatGPT.')
if not all(os.environ[name].strip() for name in ('GOOGLE_CLIENT_ID','GOOGLE_CLIENT_SECRET')):
    raise RuntimeError('Google OAuth credentials are required.')
if len(os.environ['JWT_SIGNING_KEY'].strip()) < 32 or os.environ['JWT_SIGNING_KEY'] == os.environ['STORAGE_ENCRYPTION_KEY']:
    raise RuntimeError('Use a separate random signing key of at least 32 characters.')
SCOPES = ['openid','https://www.googleapis.com/auth/userinfo.email',
          'https://www.googleapis.com/auth/youtube.readonly',
          'https://www.googleapis.com/auth/yt-analytics.readonly']
REVENUE = os.getenv('ENABLE_REVENUE','false').lower() == 'true'
if REVENUE:
    SCOPES.append('https://www.googleapis.com/auth/yt-analytics-monetary.readonly')
auth = GoogleProvider(client_id=os.environ['GOOGLE_CLIENT_ID'],
    client_secret=os.environ['GOOGLE_CLIENT_SECRET'], base_url=BASE,
    allowed_client_redirect_uris=[CALLBACK], require_authorization_consent=True,
    required_scopes=SCOPES, jwt_signing_key=os.environ['JWT_SIGNING_KEY'],
    client_storage=FernetEncryptionWrapper(key_value=RedisStore(url=REDIS),
       fernet=Fernet(os.environ['STORAGE_ENCRYPTION_KEY'].encode())))
mcp = FastMCP('YouTube Cloud — Read Only',auth=auth)

@asynccontextmanager
async def owner_client():
    token = get_access_token()
    if token is None or not token.token:
        raise PermissionError('Sign in with Google.')
    async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token.token},timeout=20,follow_redirects=False) as c:
        try:
            r=await c.get('https://openidconnect.googleapis.com/v1/userinfo')
            profile=r.json() if r.status_code==200 else {}
        except (httpx.RequestError, ValueError):
            raise PermissionError('Could not verify Google identity.') from None
        if not isinstance(profile, dict) or profile.get('email_verified') is not True or str(profile.get('email','')).casefold()!=OWNER:
            raise PermissionError('This private MCP is restricted to its configured owner.')
        yield c

@mcp.tool
async def my_channel() -> dict:
    """Read the signed-in YouTube channel's name, ID, subscriber and view totals. No edits."""
    async with owner_client() as c:
        data = await channel(c)
        return {'channels':[{'id':i['id'],'title':i.get('snippet',{}).get('title'),'statistics':i.get('statistics',{})} for i in data.get('items',[])]}

@mcp.tool
async def daily_analytics(start_date: str,end_date: str) -> dict:
    """Read daily views, watch minutes, average view duration and subscribers gained/lost. Dates YYYY-MM-DD, inclusive."""
    async with owner_client() as c:
        return await report(c,start_date,end_date,'daily')

@mcp.tool
async def top_videos(start_date: str,end_date: str) -> dict:
    """Read top 25 videos by views with watch time. Dates YYYY-MM-DD, inclusive."""
    async with owner_client() as c:
        return await report(c,start_date,end_date,'top')

@mcp.tool
async def video_retention(video_id: str,start_date: str,end_date: str) -> dict:
    """Read available audience retention for a video on the authenticated channel. Dates YYYY-MM-DD."""
    async with owner_client() as c:
        return await report(c,start_date,end_date,'retention',video_id)

@mcp.tool
async def estimated_revenue(start_date: str,end_date: str) -> dict:
    """Read estimated YouTube revenue in INR if monetized and the owner enabled monetary permission. Not AdSense payout."""
    if not REVENUE:
        return {'available':False,'reason':'Monetary permission is disabled in server configuration.'}
    async with owner_client() as c:
        return await report(c,start_date,end_date,'revenue')

if __name__=='__main__':
    mcp.run(transport='http',host='0.0.0.0',port=int(os.getenv('PORT','8080')),stateless_http=True)
