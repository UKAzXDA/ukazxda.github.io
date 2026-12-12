const projects = [
    {
        title: "ArestaCAD",
        category: "Software",
        icon: "cube",
        description: "Modelador 3D paramétrico para criar, editar e exportar objetos diretamente no navegador.",
        path: "projects/arestacad/index.html",
        links: [{ label: "Repositório", url: "https://github.com/UKAzXDA/ArestaCAD" }]
    },
    {
        title: "Aetheris3D",
        category: "Jogos",
        icon: "game",
        description: "Experiência 3D com exploração, combate e progressão, construída para rodar na web.",
        path: "projects/aetheris/index.html"
    },
    {
        title: "Limpo ROMs",
        category: "Android",
        icon: "android",
        description: "Coleção de custom ROMs otimizadas para o Samsung Galaxy J7 Prime.",
        path: "projects/limpo-roms/index.html"
    },
    {
        title: "Neptune 3 Pro",
        category: "Firmware",
        icon: "chip",
        description: "Firmware Marlin 2.1.1 Speed 4 Pro ajustado para a impressora Neptune 3 Pro.",
        links: [
            { label: "Código", url: "https://github.com/UKAzXDA/neptune-3-pro-marlin-speed4pro" },
            { label: "Download", url: "https://github.com/UKAzXDA/neptune-3-pro-marlin-speed4pro/releases/download/v1.0.0/ZNP_ROBIN_NANO.bin" }
        ]
    },
    {
        title: "Eaibook",
        category: "Software",
        icon: "book",
        description: "Aplicativos de escrita com Ollama e painel de inferência local para modelos GGUF.",
        links: [{ label: "Repositório", url: "https://github.com/UKAzXDA/Eaibook" }]
    },
    {
        title: "Ollama Studios",
        category: "IA",
        icon: "ai",
        description: "Painel web local para conversar com modelos e gerenciar o Ollama nas versões Pro e Max.",
        links: [{ label: "Repositório", url: "https://github.com/UKAzXDA/ollama_studios" }]
    },
    {
        title: "Kernel Exynos 7870",
        category: "Firmware",
        icon: "kernel",
        description: "Código-fonte aberto do kernel Samsung Exynos 7870 para desenvolvimento e customização.",
        links: [{ label: "Repositório", url: "https://github.com/UKAzXDA/android_kernel_exynos7870" }]
    },
    {
        title: "Aroma-Kyubey",
        category: "Android",
        icon: "install",
        description: "Ferramenta de instalação de ROMs com interface touch iterativa e fluxo guiado.",
        links: [{ label: "Repositório", url: "https://github.com/UKAzXDA/Aroma-Kyubey" }]
    }
];

const projectIcons = {
    cube: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m12 2 8 4.5v9L12 20l-8-4.5v-9L12 2Z"/><path d="m4 6.5 8 4.5 8-4.5M12 11v9"/></svg>',
    game: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8.5 7h7a6.5 6.5 0 0 1 6.2 8.5l-.7 2.2a2.8 2.8 0 0 1-4.7 1.1L14.8 17h-5.6l-1.5 1.8a2.8 2.8 0 0 1-4.7-1.1l-.7-2.2A6.5 6.5 0 0 1 8.5 7Z"/><path d="M7 11v4M5 13h4M16.5 12h.01M18.5 14h.01"/></svg>',
    android: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 18v-7a5 5 0 0 1 10 0v7M5 11v7M19 11v7M9 5 7.5 3.5M15 5l1.5-1.5M8 14h.01M16 14h.01"/></svg>',
    chip: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="7" y="7" width="10" height="10" rx="2"/><path d="M9 1v3M15 1v3M9 20v3M15 20v3M1 9h3M1 15h3M20 9h3M20 15h3M10 10h4v4h-4z"/></svg>',
    book: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 5a3 3 0 0 1 3-3h5v18H7a3 3 0 0 0-3 3V5ZM20 5a3 3 0 0 0-3-3h-5v18h5a3 3 0 0 1 3 3V5Z"/></svg>',
    ai: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.64 5.64l2.12 2.12M16.24 16.24l2.12 2.12M18.36 5.64l-2.12 2.12M7.76 16.24l-2.12 2.12"/><circle cx="12" cy="12" r="5"/></svg>',
    kernel: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 8h8v8H8zM10 10h4v4h-4zM12 2v6M12 16v6M2 12h6M16 12h6M5 5l4 4M15 15l4 4M19 5l-4 4M9 15l-4 4"/></svg>',
    install: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v12M8 11l4 4 4-4M5 20h14"/><path d="M7 5H5a2 2 0 0 0-2 2v11M17 5h2a2 2 0 0 1 2 2v11"/></svg>'
};

const filtersElement = document.getElementById("project-filters");
const gridElement = document.getElementById("project-grid");
const searchElement = document.getElementById("project-search");
const dialog = document.getElementById("project-dialog");
const dialogTitle = document.getElementById("dialog-title");
const dialogExternal = document.getElementById("dialog-external");
const projectFrame = document.getElementById("project-frame");
let activeCategory = "Todos";

function setTheme(theme) {
    document.documentElement.dataset.theme = theme;
    const toggle = document.getElementById("theme-toggle");
    const isDark = theme === "dark";
    toggle.setAttribute("aria-label", isDark ? "Ativar tema claro" : "Ativar tema escuro");
    localStorage.setItem("ukazxda-theme", theme);
}

function initializeTheme() {
    const savedTheme = localStorage.getItem("ukazxda-theme");
    const preferredTheme = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
    setTheme(savedTheme || preferredTheme);
}

function renderFilters() {
    const categories = ["Todos", ...new Set(projects.map(project => project.category))];
    filtersElement.replaceChildren();

    categories.forEach(category => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = `filter-button${activeCategory === category ? " active" : ""}`;
        button.textContent = category;
        button.setAttribute("aria-pressed", String(activeCategory === category));
        button.addEventListener("click", () => {
            activeCategory = category;
            renderFilters();
            renderProjects();
        });
        filtersElement.append(button);
    });
}

function createProjectCard(project) {
    const article = document.createElement("article");
    article.className = "project-card";

    const header = document.createElement("div");
    header.className = "project-card-header";
    header.innerHTML = `<span class="project-icon">${projectIcons[project.icon]}</span><span class="project-tag">${project.category}</span>`;

    const title = document.createElement("h3");
    title.textContent = project.title;
    const description = document.createElement("p");
    description.textContent = project.description;

    const actions = document.createElement("div");
    actions.className = "project-actions";

    if (project.path) {
        const previewButton = document.createElement("button");
        previewButton.type = "button";
        previewButton.className = "primary-action";
        previewButton.textContent = "Ver projeto";
        previewButton.addEventListener("click", () => openProject(project));
        actions.append(previewButton);
    }

    project.links?.forEach(link => {
        const anchor = document.createElement("a");
        anchor.href = link.url;
        anchor.target = "_blank";
        anchor.rel = "noopener noreferrer";
        anchor.textContent = link.label;
        actions.append(anchor);
    });

    article.append(header, title, description, actions);
    return article;
}

function renderProjects() {
    const query = searchElement.value.trim().toLowerCase();
    const filteredProjects = projects.filter(project => {
        const matchesCategory = activeCategory === "Todos" || project.category === activeCategory;
        const searchableText = `${project.title} ${project.category} ${project.description}`.toLowerCase();
        return matchesCategory && searchableText.includes(query);
    });

    gridElement.replaceChildren();
    if (!filteredProjects.length) {
        const empty = document.createElement("p");
        empty.className = "empty-state";
        empty.textContent = "Nenhum projeto encontrado.";
        gridElement.append(empty);
        return;
    }

    filteredProjects.forEach(project => gridElement.append(createProjectCard(project)));
}

function openProject(project) {
    dialogTitle.textContent = project.title;
    dialogExternal.href = project.path;
    projectFrame.src = project.path;
    dialog.showModal();
}

function closeProject() {
    dialog.close();
    projectFrame.src = "about:blank";
}

document.getElementById("theme-toggle").addEventListener("click", () => {
    setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
});

document.getElementById("dialog-close").addEventListener("click", closeProject);
dialog.addEventListener("click", event => {
    if (event.target === dialog) closeProject();
});
dialog.addEventListener("close", () => {
    projectFrame.src = "about:blank";
});
searchElement.addEventListener("input", renderProjects);
document.getElementById("current-year").textContent = new Date().getFullYear();

initializeTheme();
renderFilters();
renderProjects();
