export function domainToASCII(domain: string): string {
  return domain;
}

export function domainToUnicode(domain: string): string {
  return domain;
}

export const URL = globalThis.URL;
export const URLSearchParams = globalThis.URLSearchParams;

export default {
  domainToASCII,
  domainToUnicode,
  URL: globalThis.URL,
  URLSearchParams: globalThis.URLSearchParams,
};
