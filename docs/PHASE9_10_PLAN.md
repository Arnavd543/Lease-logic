# Phase 9 & 10 Implementation Plan

**Goal**: Add FastAPI backend + React frontend without breaking existing Streamlit app

## Architecture Strategy

### Zero Breaking Changes Approach

**Keep Everything Working:**
- Streamlit app (`app.py`) remains functional
- All `src/` code stays untouched
- ChromaDB vectors unchanged
- Can run Streamlit OR React (or both)

**New Additions:**
- `backend/` - FastAPI wrapping existing agents
- `frontend/` - React TypeScript UI
- MongoDB - User data, not replacing ChromaDB

### Final Directory Structure

```
leaselogic/
├── app.py                          # OLD: Streamlit (still works)
├── src/                            # OLD: Keep all existing code (UNTOUCHED)
│   ├── agents/                     # classifier, lease, law, verifier, synthesis, supervisor
│   ├── chains/                     # rag_chain, corrective_rag, query_refiner
│   ├── tools/                      # pdf_processor, embeddings, law_vectorstore
│   └── utils/                      # state, prompts
│
├── backend/                        # NEW: FastAPI application
│   ├── api/
│   │   ├── routes/
│   │   │   ├── __init__.py
│   │   │   ├── auth.py             # Login, signup, JWT
│   │   │   ├── leases.py           # Upload, list, delete leases
│   │   │   ├── queries.py          # Analyze, history
│   │   │   └── users.py            # User profile, settings
│   │   ├── deps.py                 # Dependencies (auth, db)
│   │   └── websocket.py            # Real-time analysis streaming
│   │
│   ├── db/
│   │   ├── __init__.py
│   │   ├── mongodb.py              # MongoDB connection
│   │   ├── models.py               # Pydantic models (User, Lease, Query)
│   │   └── crud.py                 # Database operations
│   │
│   ├── core/
│   │   ├── __init__.py
│   │   ├── config.py               # Settings from .env
│   │   ├── security.py             # JWT, password hashing
│   │   └── analysis.py             # Wrapper for src.agents.supervisor
│   │
│   ├── main.py                     # FastAPI app entry point
│   └── requirements.txt            # Backend-specific deps
│
├── frontend/                       # NEW: React application
│   ├── src/
│   │   ├── components/
│   │   │   ├── auth/
│   │   │   │   ├── LoginForm.tsx
│   │   │   │   └── SignupForm.tsx
│   │   │   ├── chat/
│   │   │   │   ├── ChatMessage.tsx
│   │   │   │   ├── ChatInput.tsx
│   │   │   │   └── AnalysisMetadata.tsx
│   │   │   ├── dashboard/
│   │   │   │   ├── LeaseCard.tsx
│   │   │   │   ├── QueryHistory.tsx
│   │   │   │   └── Analytics.tsx
│   │   │   ├── layout/
│   │   │   │   ├── Navbar.tsx
│   │   │   │   └── Sidebar.tsx
│   │   │   └── lease/
│   │   │       └── LeaseUpload.tsx
│   │   │
│   │   ├── pages/
│   │   │   ├── Login.tsx
│   │   │   ├── Dashboard.tsx
│   │   │   ├── LeaseView.tsx
│   │   │   └── History.tsx
│   │   │
│   │   ├── services/
│   │   │   ├── api.ts              # Axios client
│   │   │   ├── auth.ts             # Auth service
│   │   │   └── websocket.ts        # WebSocket client
│   │   │
│   │   ├── types/
│   │   │   └── index.ts            # TypeScript interfaces
│   │   │
│   │   ├── hooks/
│   │   │   ├── useAuth.ts
│   │   │   └── useAnalysis.ts
│   │   │
│   │   ├── App.tsx
│   │   └── main.tsx
│   │
│   ├── public/
│   ├── index.html
│   ├── package.json
│   ├── tsconfig.json
│   ├── vite.config.ts
│   └── tailwind.config.js
│
├── docker-compose.yml              # Updated: MongoDB + FastAPI + React + ChromaDB
├── .env.example                    # Updated with MongoDB URI
└── README.md                       # Updated with new architecture
```

## Key Design Decisions

### 1. Wrapper Pattern for Analysis

**Don't modify existing agents**, wrap them:

```python
# backend/core/analysis.py
from src.agents.supervisor import run_analysis  # Import existing

async def analyze_lease_async(query: str, lease_id: str, user_id: str):
    """
    Wrapper around existing run_analysis that adds:
    - Async support
    - Progress callbacks
    - Database logging
    - Error handling
    """

    # Call existing function (UNCHANGED)
    result = run_analysis(
        user_query=query,
        lease_collection_name=f"lease_{lease_id}",
        state_location="california"
    )

    # Add new features (logging, etc.)
    await save_to_mongodb(user_id, query, result)

    return result
```

### 2. Dual Deployment Options

Users can choose:

**Option A: Full Stack (Recommended)**
```bash
docker-compose up  # MongoDB + FastAPI + React
# Access: http://localhost:3000 (React UI)
```

**Option B: Streamlit Only (Legacy)**
```bash
streamlit run app.py  # Original Streamlit app
# Access: http://localhost:8501 (Streamlit UI)
```

**Option C: Both (Development)**
```bash
docker-compose up      # Backend + React
streamlit run app.py   # Streamlit in parallel
# Both UIs work simultaneously
```

### 3. MongoDB Schema

**Collections:**

```javascript
// users
{
  _id: ObjectId,
  email: string,
  hashed_password: string,
  created_at: datetime,
  subscription_tier: "free" | "premium",
  preferences: {
    default_state: string
  }
}

// leases
{
  _id: ObjectId,
  user_id: ObjectId,
  filename: string,
  original_name: string,
  upload_date: datetime,
  state: string,
  collection_name: string,  // ChromaDB collection ID
  file_size: number,
  metadata: {
    page_count: number,
    sections_detected: number
  }
}

// queries
{
  _id: ObjectId,
  user_id: ObjectId,
  lease_id: ObjectId,
  query_text: string,
  query_scope: "lease_only" | "law_only" | "both",
  classification_reasoning: string,
  answer: string,
  confidence: "HIGH" | "MEDIUM" | "LOW",
  quality_grade: number,
  timestamp: datetime,
  processing_time_ms: number,
  metadata: {
    iterations: number,
    lease_score: number,
    law_score: number
  }
}
```

### 4. Authentication Flow

```
1. User signs up -> Create in MongoDB
2. User logs in -> JWT token issued
3. Token stored in localStorage (React)
4. All API calls include: Authorization: Bearer <token>
5. FastAPI validates JWT on each request
6. User ID extracted from token for queries
```

### 5. WebSocket for Real-Time Updates

```typescript
// Frontend
const ws = new WebSocket('ws://localhost:8000/ws/analyze');

ws.onmessage = (event) => {
  const update = JSON.parse(event.data);

  switch(update.agent) {
    case 'classifier':
      setStatus('Classifying query...');
      break;
    case 'lease_agent':
      setStatus('Searching lease document...');
      break;
    case 'verifier':
      setStatus(`Quality: ${update.grade}/10`);
      break;
    case 'synthesizer':
      setStatus('Generating answer...');
      break;
  }
};
```

## Migration Path (No Breaking Changes)

### Stage 1: Add Backend (Phase 9)
- Create `backend/` directory
- FastAPI wraps existing agents
- MongoDB for new features
- Streamlit still works

### Stage 2: Add Frontend (Phase 10)
- Create `frontend/` directory
- React connects to FastAPI
- Streamlit still works
- Users can use either UI

### Stage 3: Production (Post-Phase 10)
- Choose primary UI (React recommended)
- Keep or deprecate Streamlit
- Both work, no forced migration

## Testing Strategy

### Phase 9 Testing
```bash
# 1. Verify Streamlit still works
streamlit run app.py

# 2. Test FastAPI backend
pytest backend/tests/

# 3. Test API endpoints
curl http://localhost:8000/api/analyze

# 4. Verify MongoDB connection
python backend/db/test_connection.py
```

### Phase 10 Testing
```bash
# 1. Verify Streamlit still works
streamlit run app.py

# 2. Verify FastAPI still works
curl http://localhost:8000/health

# 3. Test React frontend
cd frontend && npm run dev

# 4. Integration test
npm run test:e2e
```

## Rollback Plan

If anything breaks:

```bash
# Option 1: Remove new directories
rm -rf backend/ frontend/

# Option 2: Use git
git checkout main  # Before Phase 9/10

# Option 3: Docker
docker-compose down  # Stop new services
streamlit run app.py  # Back to Streamlit
```

Original functionality preserved!

## Success Criteria

**Phase 9 Complete When:**
- [ ] FastAPI backend running
- [ ] MongoDB connected
- [ ] API endpoints work
- [ ] Authentication functional
- [ ] Streamlit app STILL WORKS
- [ ] All existing tests pass

**Phase 10 Complete When:**
- [ ] React app running
- [ ] UI connects to FastAPI
- [ ] Login/signup works
- [ ] Lease upload works
- [ ] Query analysis works
- [ ] Streamlit app STILL WORKS
- [ ] All tests pass

## Resources Needed

**Phase 9:**
- MongoDB Atlas account (free tier)
- FastAPI knowledge
- 2-3 days implementation time

**Phase 10:**
- React/TypeScript knowledge
- Tailwind CSS (or MUI)
- 3-4 days implementation time

**Total:** 1 week for both phases

## Next Steps

1. Review this plan
2. Confirm architecture approach
3. Proceed to Phase 9 implementation guide
4. Then Phase 10 implementation guide
