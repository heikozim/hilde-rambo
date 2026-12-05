/*
 * Part of rambo.
 *
 * SPDX-FileCopyrightText: 2026 Heiko Zimmermann
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 *
 * The copy buttons of the administration: each names the element whose
 * text it copies in data-copy and says data-done once it is copied.
 * Without this script the buttons stay hidden and the text is selected by
 * hand.
 */
"use strict";
document.querySelectorAll("button[data-copy]").forEach(function (button) {
	var source = document.getElementById(button.getAttribute("data-copy"));
	if (!source || !navigator.clipboard) {
		return;
	}
	button.hidden = false;
	button.addEventListener("click", function () {
		var text = source.value !== undefined ? source.value : source.textContent;
		navigator.clipboard.writeText(text).then(function () {
			button.textContent = button.getAttribute("data-done");
		});
	});
});
