// ブログ下書き Markdown（collector/output/blog_draft_YYYY_MM.md）をサイトで返すときの加工。
//
// 下書きには WordPress の記事を書くための材料（トピックス候補）が入る。
// ポートフォリオサイトは事実の置き場なので、書き手向けのセクションは返さない。

/** サイトに出さない下書き専用セクション（collector の blog_template.md のマーカー ID） */
const DRAFT_ONLY_SECTIONS = ["native-topics"] as const;

const marker = (kind: "start" | "end", id: string): string =>
  `<!-- pokebros-monthly-section:${kind}:${id} -->`;

/**
 * 下書き専用セクションを、開始マーカーから終了マーカーまで取り除く。
 * 終了マーカーが無い壊れた下書きでは、開始マーカー以降をすべて取り除く
 * （書き手向けのメモを誤って公開するより、末尾が欠ける方を選ぶ）。
 */
export function stripDraftOnlySections(content: string): string {
  let result = content;
  for (const id of DRAFT_ONLY_SECTIONS) {
    const start = marker("start", id);
    const end = marker("end", id);
    for (
      let from = result.indexOf(start);
      from !== -1;
      from = result.indexOf(start)
    ) {
      const to = result.indexOf(end, from + start.length);
      if (to === -1) {
        result = `${result.slice(0, from).trimEnd()}\n`;
        break;
      }
      let after = to + end.length;
      if (result[after] === "\n") after += 1;
      result = result.slice(0, from) + result.slice(after);
    }
  }
  return result;
}
