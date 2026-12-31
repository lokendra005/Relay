# KaryaTrail public site and pilot requests

KaryaTrail serves the homepage, [workflow guide](../cutover/web/workflows.html) and invoice guide through `cutover.app:create_app`. The standalone `build_site.py` builds the earlier procurement sandbox. It has its own interface and no KaryaTrail accounts.

## Deployment settings

Keep existing private deployments at their defaults. To publish the marketing pages, follow [workspace hosting](WORKSPACE.md#private-team-deployment) on an instance intended for public use. Add the following settings to that service, replacing the example addresses before startup.

```sh
export RELAY_PUBLIC_HOST=agents.example.org
export RELAY_INDEX_PUBLIC_SITE=1
export RELAY_PILOT_URL='https://forms.example.org/pilot'
```

- Use a lowercase DNS hostname without a scheme, port or path. Preserve the Host header and trusted HTTPS scheme at the proxy.
- With indexing enabled, only HTTPS requests to the configured hostname receive absolute canonical URLs, JSON-LD, link preview images and a sitemap. The sitemap includes `/`, `/workflows` and `/cutover`. Localhost stays excluded.
- Without the indexing flag, the service returns a no-index response header, blocks crawling in `robots.txt` and omits the sitemap. Crawling preferences do not provide access control. Keep authentication, deployment isolation and service restrictions in place.
- The pilot URL is optional. The homepage keeps **Open workspace** by default. Supplying an HTTPS form URL enables **Request a pilot**. KaryaTrail links to the form without sending a referrer. It does not embed the form, load analytics or collect lead data. Keep credentials, invitation codes and private data out of this public URL.

## Verify before announcing

1. Open the public URL while signed out. Check the hero demo with a changed policy and a fresh approval. Follow each workflow link and confirm the channel survives sign-in.
2. Inspect `/robots.txt` and `/sitemap.xml` over HTTPS. Each listed page should return 200 with one canonical URL, a distinct title and a working 1200 × 630 image. Check that `/work`, `/review` and `/signin` return `X-Robots-Tag: noindex, nofollow`. An unauthenticated `/api/work/jobs` request should return 401.
3. Open **Request a pilot** in a private tab. Check the destination, operator identity and privacy notice. Use a test submission you control before sharing the link. Keep initial questions to work email, team, workflow and the last handoff that needed correction.
4. Verify domain ownership in Search Console. Submit `/sitemap.xml`, inspect the public URLs and monitor non-branded queries, clicks and qualified pilot requests separately. Indexing and ranking are decisions made by the search engine.

## Reference

Google documents [canonical URLs](https://developers.google.com/search/docs/crawling-indexing/consolidate-duplicate-urls), [sitemap submission](https://developers.google.com/search/docs/crawling-indexing/sitemaps/build-sitemap), [site names](https://developers.google.com/search/docs/appearance/structured-data/site-name) and [crawler response headers](https://developers.google.com/search/docs/crawling-indexing/robots-meta-tag). Link previews follow the [Open Graph protocol](https://ogp.me/).
