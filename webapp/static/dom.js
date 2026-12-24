// The DOM helpers of each page. A page lists this script before the scripts
// that call it.
//
// A value goes in as a text node or as an attribute value, never as markup:
// no helper here sets innerHTML.
const { el, show, showTable, h, svg, button, popupMenu } = (() => {
  const SVG_NS = "http://www.w3.org/2000/svg";
  // The keys of `h` that set a property and not an attribute, and the name of
  // that property. `h` sets each one after the children, so the `value` of a
  // select picks one of its options.
  const PROPERTIES = { class: "className", value: "value", checked: "checked", disabled: "disabled" };

  // Gives `node` the keys of `attrs` and appends `children`. A key `on` holds
  // an event listener for each event name. A key of `properties` sets that
  // property. Each other key sets an attribute, and `true` sets an empty one.
  // A value or a child of null, undefined or false adds nothing. A string
  // child becomes a text node.
  const fill = (node, attrs, children, properties) => {
    const later = [];
    for (const [key, value] of Object.entries(attrs)) {
      if (value == null || value === false) continue;
      if (key === "on") {
        for (const [event, handler] of Object.entries(value)) node.addEventListener(event, handler);
      } else if (Object.hasOwn(properties, key)) {
        later.push([properties[key], value]);
      } else {
        node.setAttribute(key, value === true ? "" : value);
      }
    }
    node.append(...children.flat(Infinity).filter((child) => child != null && child !== false));
    for (const [property, value] of later) node[property] = value;
    return node;
  };

  // An HTML element with its attributes and its children.
  const h = (tag, attrs = {}, ...children) => fill(document.createElement(tag), attrs, children, PROPERTIES);

  return {
    // The element with the ID `id`.
    el: (id) => document.getElementById(id),
    // Puts `text` in `box`, an element or the ID of one, and hides that
    // element while `text` is empty.
    show: (box, text) => {
      const node = typeof box === "string" ? document.getElementById(box) : box;
      node.textContent = text;
      node.hidden = !text;
    },
    // Shows the table with the ID `table` where `count` is more than 0, and
    // the line with the ID `empty` where it is 0.
    showTable: (table, empty, count) => {
      document.getElementById(table).hidden = !count;
      document.getElementById(empty).hidden = Boolean(count);
    },
    h,
    // An SVG element with its attributes and its children. Each key other
    // than `on` sets an attribute.
    svg: (tag, attrs = {}, ...children) => fill(document.createElementNS(SVG_NS, tag), attrs, children, {}),
    // A button with the text `text` that runs `onClick`, of the class
    // `className` where one is given.
    button: (text, onClick, className) => h("button", { type: "button", class: className, on: { click: onClick } }, text),
    // Makes `menu` the menu of the button `opener`. A click on `opener` opens
    // or closes it, and an open menu puts the focus on its first item. The
    // arrow keys move the focus between its items. Escape closes it and gives
    // the focus back to `opener`. A click on an item, or outside the button
    // and the menu, closes it. The menu opens above `opener`, with the class
    // `above`, when the window has no room for it below and more room above.
    popupMenu: (opener, menu) => {
      const items = [...menu.querySelectorAll("[role=menuitem]")];
      const open = (shown) => {
        menu.hidden = !shown;
        opener.setAttribute("aria-expanded", String(shown));
        if (!shown) return;
        // The menu hangs from its positioned parent. The sum of its margins
        // is the same above and below.
        const { top, bottom } = menu.offsetParent.getBoundingClientRect();
        const { marginTop, marginBottom } = getComputedStyle(menu);
        const height = menu.offsetHeight + parseFloat(marginTop) + parseFloat(marginBottom);
        const below = window.innerHeight - bottom;
        menu.classList.toggle("above", below < height && top > below);
        items[0].focus();
      };
      opener.addEventListener("click", () => open(menu.hidden));
      menu.addEventListener("keydown", (event) => {
        if (event.key === "Escape") {
          open(false);
          opener.focus();
        } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
          event.preventDefault();
          const step = event.key === "ArrowDown" ? 1 : -1;
          const at = items.indexOf(document.activeElement);
          items[(at + step + items.length) % items.length].focus();
        }
      });
      items.forEach((item) => item.addEventListener("click", () => open(false)));
      document.addEventListener("click", (event) => {
        if (!menu.hidden && !opener.contains(event.target) && !menu.contains(event.target)) open(false);
      });
    },
  };
})();
