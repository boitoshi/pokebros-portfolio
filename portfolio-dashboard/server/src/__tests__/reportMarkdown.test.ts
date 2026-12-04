import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { stripDraftOnlySections } from "../services/reportMarkdown.js";

const __dirname = dirname(fileURLToPath(import.meta.url));

const topics = [
  "<!-- pokebros-monthly-section:start:native-topics -->",
  "## トピックス候補",
  "",
  "### 任天堂の開示（決算短信・配当）",
  "",
  "今回の決算で気になった点は何でしたか？",
  "<!-- pokebros-monthly-section:end:native-topics -->",
].join("\n");

const draft = [
  "<!-- pokebros-monthly-section:start:native-intro -->",
  "今月の振り返り",
  "<!-- pokebros-monthly-section:end:native-intro -->",
  topics,
  "<!-- pokebros-monthly-section:start:native-tail -->",
  "## 関連リンク",
  "<!-- pokebros-monthly-section:end:native-tail -->",
  "",
].join("\n");

describe("stripDraftOnlySections", () => {
  it("トピックス候補のセクションだけを取り除き、前後のセクションは残す", () => {
    const result = stripDraftOnlySections(draft);
    expect(result).not.toContain("トピックス候補");
    expect(result).not.toContain("気になった点");
    expect(result).not.toContain("native-topics");
    expect(result).toBe(
      [
        "<!-- pokebros-monthly-section:start:native-intro -->",
        "今月の振り返り",
        "<!-- pokebros-monthly-section:end:native-intro -->",
        "<!-- pokebros-monthly-section:start:native-tail -->",
        "## 関連リンク",
        "<!-- pokebros-monthly-section:end:native-tail -->",
        "",
      ].join("\n"),
    );
  });

  it("トピックス候補が無い下書きはそのまま返す", () => {
    const plain = draft.replace(`${topics}\n`, "");
    expect(stripDraftOnlySections(plain)).toBe(plain);
  });

  it("終了マーカーが無い壊れた下書きでは、開始マーカー以降を出さない", () => {
    const broken = draft.replace(
      "<!-- pokebros-monthly-section:end:native-topics -->",
      "",
    );
    const result = stripDraftOnlySections(broken);
    expect(result).not.toContain("トピックス候補");
    expect(result).toContain("今月の振り返り");
  });

  it("collector のテンプレートと同じマーカー ID を使っている", () => {
    // マーカーの書き方が collector 側で変わったら、ここで気づけるようにする
    const template = readFileSync(
      resolve(__dirname, "../../../collector/templates/blog_template.md"),
      "utf-8",
    );
    expect(template).toContain(
      "<!-- pokebros-monthly-section:start:native-topics -->",
    );
    expect(template).toContain(
      "<!-- pokebros-monthly-section:end:native-topics -->",
    );
  });
});
