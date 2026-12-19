// Barrel: re-exports the HTTP client and every feature service so existing
// `import { xService } from '../services/api'` lines keep working unchanged.
// Add new endpoints to the matching services/<feature>.ts file, not here.
export { default, API_URL, clearApiCache } from './http';
export * from './auth';
export * from './courses';
export * from './admin';
export * from './assistant';
export * from './enrollment';
export * from './uploads';
export * from './graph';
export * from './schedule';
export * from './notifications';
export * from './stream';
export * from './assignments';
export * from './outcomes';
export * from './contentGeneration';
export * from './practice';
export * from './assessment';
export * from './study';
export * from './adaptive';
export * from './analytics';
export * from './curriculum';
export * from './rubricTemplates';
