const type = document.querySelector("#field-kind");
const category = document.querySelector("#field-category");
function filterCategories() {
  if (!type || !category) return;
  for (const group of category.querySelectorAll("optgroup")) {
    group.disabled = group.dataset.kind !== type.value;
    group.hidden = group.disabled;
  }
  if (category.selectedOptions[0]?.parentElement.disabled) {
    const first = category.querySelector("optgroup:not([disabled]) option");
    category.value = first ? first.value : "";
  }
}
type?.addEventListener("change", filterCategories);
filterCategories();

for (const wallet of document.querySelectorAll("[data-account-field]")) {
  const account = document.querySelector(`[name="${wallet.dataset.accountField}"]`);
  function filterWallets() {
    for (const option of wallet.options) {
      option.disabled = option.dataset.owner !== account.value;
      option.hidden = option.disabled;
    }
    if (!wallet.value || wallet.selectedOptions[0]?.disabled) {
      wallet.value = [...wallet.options].find(option => !option.disabled)?.value ?? "";
    }
  }
  account.addEventListener("change", filterWallets);
  filterWallets();
}
