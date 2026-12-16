"""Read the existing A2/B1 reviewer template's graded answers without modifying it."""

FRONT_SCRIPT = r"""
(() => {
    const state = window.__a2QuizState;
    if (!document.getElementById("a2-shell") || window.__a2AnswerSide !== false ||
        typeof state?.key !== "string" || !state.key || !Number.isSafeInteger(state.b1Turn)) return null;
    return [state.key, state.b1Turn];
})()
"""

# Pass the [key, appearance seed] observed on the front to this function.
SCRIPT = r"""
((front) => {
    const root = document.getElementById("a2-answer-shell");
    const state = window.__a2QuizState;
    if (!root || root.hidden || root.style.display === "none" || window.__a2AnswerSide !== true || !Array.isArray(front) ||
        !state || state.key !== front[0] || state.b1Turn !== front[1]) return [];

    const capture = [];
    const read = (node) => (node?.textContent || "").trim();
    const elementText = (node) => Array.from(node?.childNodes || [])
        .filter((child) => child.nodeType === 3)
        .map((child) => child.textContent).join("").trim();
    function add(field, given, expected, reason) {
        if (!field || !expected || given === expected || capture.length >= 24 ||
            [field, given, expected, reason].some((value) => value.length > 500)) return;
        if (!capture.some((row) => row.field === field && row.given === given && row.expected === expected))
            capture.push({field, given, expected, reason});
    }

    if (state.wasCorrect === false) {
        if (state.mode === "choice" && typeof state.selectedMeaning === "string" && state.selectedMeaning.trim())
            add("释义选择", state.selectedMeaning.trim(), read(root.querySelector("#recognition-meaning-answer")), "选错了本词的中文释义");
        if (state.mode === "judge" && typeof state.truth === "boolean" && typeof state.judgeMeaning === "string") {
            add("释义判断", state.truth ? "错误" : "正确", state.truth ? "正确" : "错误",
                "判断的释义是「" + state.judgeMeaning.trim() + "」");
        }
    }

    const grammarSection = root.querySelector("#grammar-result-section");
    const wrong = ".grammar-result-row.grammar-bad:not(.grammar-good, .b1-unconfirmed, .b1-near, .b1-regional)";
    const grammar = state.grammarAnswers || {};
    const grammarRows = grammarSection?.querySelectorAll("#grammar-result-grid .grammar-result-row") || [];
    // A pure flip without typing exposes the card as a reference. Only log
    // missing fields when the learner actually attempted an answer on this side.
    const attempted = Array.from(grammarRows).some((row) => {
        const value = row.dataset.grammarKey ? grammar[row.dataset.grammarKey] : state.mode === "cloze" ? state.clozeAnswer : "";
        return typeof value === "string" && value.trim();
    });
    if (grammarSection && grammarSection.style.display !== "none" && attempted) {
        for (const row of grammarRows) {
            if (!row.matches(wrong) || row.closest("[hidden], .b1-omit")) continue;
            const key = row.dataset.grammarKey || "";
            const cloze = !key && state.mode === "cloze" &&
                read(row.querySelector(".grammar-result-label")) === "例句缺词";
            if ((!key && !cloze) || key === "b1_optional_fixed_prep" ||
                row.querySelector(".b1-feedback, .b1-spell-warning")) continue;
            const answer = elementText(row.querySelector(".grammar-result-answer"));
            // Alternative references, locally missing source data and informal
            // advice have no standard answer for this exercise.
            if (!answer.startsWith("标准答案：")) continue;
            const expected = answer.slice("标准答案：".length).trim();
            const labelNode = row.querySelector(".grammar-result-label");
            const label = elementText(labelNode) || read(labelNode);
            const group = row.closest(".b1-answer-group");
            const context = read(group?.querySelector(".b1-usage-title")) || read(labelNode?.querySelector(".grammar-result-context"));
            const field = context && !label.includes(context) ? label + "（" + context + "）" : label;
            const input = row.dataset.nounInput ?? (cloze ? state.clozeAnswer : grammar[key]);
            const given = typeof input === "string" ? input.trim() : "";
            if (!given && !cloze && !state.shownGrammarKeys?.includes(key)) continue;
            const note = read(row.querySelector(".b1-case-note"));
            add(field, given, expected, given ? note || reasonFor(key, label, given, expected, cloze) : "漏填");
        }
    }

    // Older typing cards with no dedicated grammar rows use Anki's diff.
    const typed = root.querySelector("#typed-back");
    if (typed && !typed.hidden && typed.style.display !== "none" &&
        (state.mode === "typing" || state.mode === "listening")) {
        const arrow = typed.querySelector("code#typeans > #typearrow");
        if (arrow) {
            let given = "", expected = "", afterArrow = false;
            for (const part of arrow.parentElement.children) {
                if (part === arrow) afterArrow = true;
                else if (afterArrow) expected += part.textContent;
                else if (!part.classList.contains("typeMissed")) given += part.textContent;
            }
            if (given.trim()) add("德语拼写", given.trim(), expected.trim(), "输入的德语词形与参考拼写不符");
        }
    }
    return capture;

    function reasonFor(key, label, given, expected, cloze) {
        if (cloze) return "例句中的缺词需要使用与语境相符的词形";
        if (/(?:^|_)singular(?:_|$)/.test(key)) {
            const article = /^(der|die|das)\b/i.exec(expected)?.[1].toLowerCase();
            const supplied = /^(der|die|das|r|e|s)(?=\s|$)/i.exec(given)?.[1].toLowerCase();
            const actual = ({r:"der", e:"die", s:"das"})[supplied] || supplied;
            if (article && article !== actual)
                return actual ? "定冠词应为 " + article : "缺少定冠词 " + article;
            return "名词单数词形与参考答案不符";
        }
        if (/(?:^|_)plural(?:_|$)/.test(key)) {
            if (/^die\s/i.test(expected) && /^(?:der|das)\s/i.test(given)) return "复数的定冠词是 die";
            return "复数词形或复数冠词与参考答案不符";
        }
        if (/participle_2_aux/.test(key)) return "此用法的助动词或第二分词与参考答案不符";
        if (/preposition/.test(key)) {
            const pair = /^(.+?)\s*\+\s*([ADGN])$/i.exec(expected);
            if (pair) return "这一搭配使用 " + pair[1] + "，要求" + caseName(pair[2]);
            return "核对固定介词与它要求的格";
        }
        if (/case/.test(key)) {
            if (/^kein Kasus$/i.test(expected)) return "这一用法没有直接支配的格宾语";
            const grammaticalCase = caseName(expected);
            return grammaticalCase ? "这一用法要求" + grammaticalCase : "语境要求的格与所填答案不同";
        }
        if (/reflexive/.test(key)) return "反身用法标记与参考答案不符";
        if (/^(?:present_|past)/.test(key)) return "此用法的动词变位与参考答案不符";
        if (/中文|含义|词义|翻译/.test(label)) return "释义与该题参考答案不一致";
        return "该字段与参考答案不匹配";
    }
    function caseName(value) {
        return ({A:"宾格（A）", D:"与格（D）", G:"属格（G）", N:"主格（N）"})[value.toUpperCase()];
    }
})
"""
