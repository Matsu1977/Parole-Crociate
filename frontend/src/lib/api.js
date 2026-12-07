import axios from "axios";

const API = `${process.env.REACT_APP_BACKEND_URL}/api`;

export const api = axios.create({ baseURL: API });

// The server issues each player an opaque token at create/join time. It is
// stored inside the saved player object in sessionStorage and resent here
// automatically: players never see it or type it (no login, no password).
function tokenFor(code) {
  try {
    const saved = sessionStorage.getItem(`cw_player_${code}`);
    return saved ? JSON.parse(saved)?.token || "" : "";
  } catch {
    return "";
  }
}

function authHeaders(code) {
  const token = tokenFor(code);
  return token ? { "X-Player-Token": token } : {};
}

export const createRoom = (name, difficulty) =>
  api.post("/rooms", { name, difficulty }).then((r) => r.data);
export const joinRoom = (code, name) =>
  api
    .post(`/rooms/${code}/join`, { name }, { headers: authHeaders(code) })
    .then((r) => r.data);
export const getPuzzle = (code) => api.get(`/rooms/${code}/puzzle`).then((r) => r.data);
export const getState = (code, playerId) =>
  api.get(`/rooms/${code}/state`, { params: { player_id: playerId } }).then((r) => r.data);
export const setCell = (code, playerId, row, col, letter) =>
  api
    .post(
      `/rooms/${code}/cell`,
      { player_id: playerId, row, col, letter },
      { headers: authHeaders(code) }
    )
    .then((r) => r.data);
export const setFocus = (code, playerId, row, col, direction) =>
  api
    .post(
      `/rooms/${code}/focus`,
      { player_id: playerId, row, col, direction },
      { headers: authHeaders(code) }
    )
    .then((r) => r.data);
export const newPuzzle = (code) =>
  api.post(`/rooms/${code}/new`, null, { headers: authHeaders(code) }).then((r) => r.data);
