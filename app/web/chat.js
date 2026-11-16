// Appended by Discord Image Explorer to a chat export as it is served, for "Open in chat".
// The export file on disk is never changed.
//
// DiscordChatExporter's page scrolls smoothly, and its images take up no room until they
// load. A link to one message therefore glides down the whole page, loading every image it
// passes, and stops where the message used to be: thousands of pixels short of it. This jumps
// straight to the message instead, and holds it there while the images around it arrive.
(() => {
  "use strict";
  const target = document.getElementById(location.hash.slice(1));
  if (!target) return;

  // Leave some of the conversation before the message in view. The browser's own jump to
  // the link honours this margin too, so both land in the same place.
  target.style.scrollMarginTop = "15vh";
  const jump = () => target.scrollIntoView({ behavior: "instant", block: "start" });

  const settle = new ResizeObserver(jump);    // the page grows whenever an image loads
  const release = () => settle.disconnect();  // from the first scroll on, the reader is in charge
  for (const type of ["wheel", "touchstart", "keydown", "mousedown"]) {
    window.addEventListener(type, release, { once: true, passive: true });
  }
  setTimeout(release, 8000);
  settle.observe(document.body);
  jump();

  // The exporter's own style for a message that has just been jumped to.
  target.classList.add("chatlog__message-container--highlighted");
  setTimeout(() => target.classList.remove("chatlog__message-container--highlighted"), 4000);
})();
