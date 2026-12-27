export type DocsTopic = {
  id: string;
  title: string;
  summary: string;
  body: string;
  related: string[];
};

export type DocsCatalog = {
  space?: string;
  description?: string;
  topics: DocsTopic[];
};
